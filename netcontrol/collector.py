"""Coleta feita pelo próprio servidor, com as mesmas leituras do agente local."""
import logging
import time
from concurrent.futures import ThreadPoolExecutor

from django.db import close_old_connections
from django.utils import timezone

from agent_netcontrol import agent_netcontrol as reader

from . import rdp
from .credentials import credentials_for
from .crypto import CredentialError
from .ingest import clean_sample, finish_batch, record_sample
from .models import MacTable, NetworkAsset, PollHistory

log = logging.getLogger(__name__)
NO_INTERNET = 'O GesTi está sem internet; estado do servidor externo desconhecido'
PATH_ERROR = 'O servidor não alcança o roteador nem a rede; estado do equipamento desconhecido'


class Memory:
    """Estado entre rodadas (último log lido); recomeça com o processo."""
    def __init__(self):
        self.values = {}

    def get(self, key, default=None):
        return self.values.get(key, default)

    def set(self, key, value):
        self.values[key] = value


def pending(now=None):
    now = now or timezone.now()
    assets = NetworkAsset.objects.filter(enabled=True, collection_mode='central', ip__isnull=False).exclude(protocol='none').order_by('pk')
    # Half a second of slack keeps the cadence of the previous sample.
    asked = set(MacTable.objects.filter(requested_at__isnull=False).values_list('asset_id', flat=True))
    return [a for a in assets if a.last_checked is None or a.pk in asked or (now - a.last_checked).total_seconds() >= a.expected_interval - 0.5]


def describe(asset):
    return {'id': asset.pk, 'name': asset.name, 'kind': asset.kind, 'ip': asset.ip, 'protocol': asset.protocol, 'port': asset.effective_port,
            'web_port': asset.web_port, 'web_https': asset.web_https, 'username': asset.username, 'verify_tls': asset.verify_tls,
            'snmp_auth': asset.snmp_auth, 'snmp_priv': asset.snmp_priv}


class CentralCollector:
    def __init__(self):
        self.reader = reader.Collector({'PING_COUNT': 4}, Memory())
        self.probe = self.reader.probe

    def read(self, asset):
        device, problem = describe(asset), ''
        try:
            device['credentials'] = credentials_for(asset)
        except (CredentialError, ValueError) as error:
            device['credentials'], problem = {}, str(error)[:200]
        device['credentials'] = {k: v for k, v in device['credentials'].items() if v}
        sample = self.probe(device, timezone.now().isoformat())
        if asset.protocol == 'routeros' and not problem:
            self.read_rest(asset, device, sample)
        if asset.services and asset.protocol == 'http_icmp':
            self.read_services(asset, sample)
        if asset.protocol == 'rdp':
            self.read_rdp(asset, sample)
        if problem and sample['checks']['management'] is None:
            sample['checks']['error'] = problem
        return sample

    @staticmethod
    def read_services(asset, sample):
        sample['services'] = [{'port': port, 'ok': rdp.port_open(asset.ip, port)} for port in asset.services]
        if any(s['ok'] for s in sample['services']):
            sample['checks']['management'] = True

    @staticmethod
    def read_rdp(asset, sample):
        checks = sample['checks']
        checks['management'], latency, checks['error'] = rdp.check(asset.ip, asset.effective_port)
        if checks['management'] and not checks['icmp']:
            # Cloud firewalls usually drop ping; that is not packet loss.
            checks.update(icmp=None, packet_loss=None, latency_ms=latency)

    def read_rest(self, asset, device, sample):
        """RouterOS REST v7: os campos são os mesmos da API nativa."""
        import requests
        if not asset.verify_tls:
            sample['checks'].update(management=False, error='TLS não verificado: configure certificado válido')
            return
        try:
            def get(path):
                response = requests.get(f'https://{asset.ip}:{asset.effective_port}/rest/{path}', timeout=8, verify=True,
                                        auth=(asset.username, device['credentials']['password']), headers={'Accept': 'application/json'})
                response.raise_for_status()
                return response.json()
            data = reader.parse_routeros(get('system/resource'), [], get('interface'), [], [], None, [], None)
        except (requests.RequestException, ValueError, AttributeError, TypeError) as error:
            sample['checks'].update(management=False, error=f'RouterOS REST não respondeu ({type(error).__name__})')
            return
        sample['checks']['management'] = True
        sample['system'] = data['system']
        sample['interfaces'] = self.reader.rates(asset.pk, data['ports'], time.monotonic())

    def collect(self, assets):
        """Consulta em paralelo e grava em sequência. Devolve {id: detalhe}."""
        asked = MacTable.objects.filter(asset__in=assets, requested_at__lte=timezone.now())
        for pk in asked.values_list('asset_id', flat=True):
            self.reader.discovered.pop(pk, None)
        started = timezone.now()
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [(asset, pool.submit(self.read, asset)) for asset in assets]
            samples = []
            for asset, future in futures:
                try:
                    samples.append((asset, future.result()))
                except Exception as error:
                    # Library errors may carry credentials: only the type is logged.
                    log.error('Coleta de rede interrompida: equipamento %s (%s)', asset.pk, type(error).__name__)
        # Everything silent at once points at the path. The router keeps its own
        # outage; devices behind it are unknown instead of falsely unavailable.
        outside = [(a, s) for a, s in samples if rdp.is_public(a.ip)]
        inside = [(a, s) for a, s in samples if not rdp.is_public(a.ip)]
        silent = [s for _, s in outside if not any(s['checks'][k] for k in ('icmp', 'web', 'management'))]
        if silent and not rdp.internet():
            reader.mark_isolated(silent, NO_INTERNET)
        if reader.all_failed([s for _, s in inside]):
            for asset, sample in inside:
                if asset.kind != 'router':
                    reader.mark_isolated([sample], PATH_ERROR)
        results, stamps = {}, {}
        for asset, sample in samples:
            now = timezone.now()
            data = clean_sample(sample, now)
            record_sample(asset.pk, data, 'central', now=now)
            stamps[asset.pk] = [data['collected_at']]
            checks = data['checks']
            responded = any(checks.values())
            detail = data['error'] or (f'{len(data["interfaces"])} interfaces consultadas' if data['interfaces'] else 'Respondeu às verificações' if responded else 'Sem resposta')
            successful = responded and checks['management'] is not False
            last = asset.checks.first()
            # Samples already keep every round; this older log keeps the changes.
            if not last or (last.successful, last.detail) != (successful, detail):
                PollHistory.objects.create(asset=asset, successful=successful, detail=detail)
            results[asset.pk] = detail
        finish_batch(stamps)
        # Answered or not, the search is over for these devices.
        MacTable.objects.filter(asset__in=assets, requested_at__lte=started).update(requested_at=None)
        return results


def run_forever(write, maintenance):
    collector, last = CentralCollector(), 0
    while True:
        close_old_connections()
        try:
            assets = pending()
            if assets:
                results = collector.collect(assets)
                for asset in assets:
                    write(f'{asset.name}: {results.get(asset.pk, "coleta interrompida")}')
            if time.monotonic() - last >= 60:
                last = time.monotonic()
                maintenance()
        except Exception as error:
            log.error('Ciclo de coleta de rede interrompido (%s)', type(error).__name__)
            time.sleep(10)
        time.sleep(2)
