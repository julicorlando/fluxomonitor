import os
import uuid

from django.core.management.base import BaseCommand
from django.utils import timezone

from netcontrol.forms import CREDENTIAL_ENV
from netcontrol.ingest import finish_batch, record_sample
from netcontrol.models import NetworkAsset, Interface, PollHistory
from netcontrol.snmp import collect_snmp


def credential(asset, name, label):
    """Credencial cifrada no banco ou, para cadastros anteriores, variável de ambiente."""
    if asset.secret_ciphertext:
        value = asset.get_credentials().get(name)
        if value:
            return value
    if not asset.credential_env:
        raise ValueError(f'Configure {label} no cadastro do equipamento.')
    if not CREDENTIAL_ENV.fullmatch(asset.credential_env):
        raise ValueError('Variável de ambiente não permitida: use os prefixos NETCONTROL_ ou CRED_.')
    value = os.getenv(asset.credential_env)
    if not value:
        raise ValueError(f'Variável de ambiente com {label} não disponível no coletor.')
    return value


def poll_snmp_asset(asset):
    if not asset.ip:
        raise ValueError('Configure o IP do equipamento.')
    result = collect_snmp(asset.ip, credential(asset, 'community', 'a comunidade SNMP'))
    return [{'index': i['index'], 'name': i['name'], 'status': i.get('status', 'unknown'),
             'speed_bps': i.get('speed_bps'), 'mac': i.get('mac', '')} for i in result['interfaces']], 'via SNMP'


def poll_routeros_asset(asset):
    import requests
    if not asset.ip or not asset.username:
        raise ValueError('Configure IP e usuário de leitura.')
    if not asset.verify_tls:
        raise ValueError('TLS não verificado: configure certificado válido')
    password = credential(asset, 'password', 'a senha RouterOS')
    response = requests.get(f'https://{asset.ip}:{asset.effective_port}/rest/interface', auth=(asset.username, password),
                            timeout=8, verify=True, headers={'Accept': 'application/json'})
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, list):
        raise ValueError('Resposta REST inesperada')
    # A REST interface index may not be numeric; use persistent name for identity.
    known = dict(Interface.objects.filter(asset=asset).values_list('name', 'index'))
    items = []
    for row in data:
        name = row.get('name', row.get('.id', ''))
        if not name:
            continue
        if name not in known:
            used = set(known.values())
            known[name] = next(j for j in range(1, 65536) if j not in used)
        items.append({'index': known[name], 'name': name[:120], 'speed_bps': None, 'mac': row.get('mac-address', '') or '',
                      'status': 'online' if row.get('running') in (True, 'true', 'yes') else 'offline',
                      'physical': row.get('type', 'ether') in ('ether', 'sfp', 'wlan', 'wifi')})
    return items, ''


class Command(BaseCommand):
    help = 'Consulta RouterOS REST e SNMP v2c a partir do servidor, em modo somente leitura.'

    def add_arguments(self, parser):
        parser.add_argument('--asset', type=int)

    def handle(self, *args, **options):
        assets = NetworkAsset.objects.filter(enabled=True, collection_mode='central', protocol__in=NetworkAsset.CENTRAL_PROTOCOLS)
        if options['asset']:
            assets = assets.filter(pk=options['asset'])
        for asset in assets:
            items, error = [], ''
            try:
                items, suffix = poll_snmp_asset(asset) if asset.protocol == 'snmp' else poll_routeros_asset(asset)
                detail = f'{len(items)} interfaces consultadas {suffix}'.strip()
            except Exception as exc:
                error = detail = str(exc)[:200]
            now = timezone.now()
            # A failed query is inconclusive here: it is stored, but is not downtime.
            data = {'event_id': uuid.uuid4(), 'collected_at': now, 'latency_ms': None, 'packet_loss': None, 'error': error,
                    'checks': {'icmp': None, 'web': None, 'management': not error}, 'system': {}, 'logs': [],
                    'interfaces': [{'physical': True, 'rx_bps': None, 'tx_bps': None, 'errors': 0, 'crc_errors': 0, **i} for i in items]}
            record_sample(asset.pk, data, 'central', now=now)
            finish_batch({asset.pk: [now]}, now)
            PollHistory.objects.create(asset=asset, successful=not error, detail=detail)
            self.stdout.write(f'{asset.name}: {detail}')
