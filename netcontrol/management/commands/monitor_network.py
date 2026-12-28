import os
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from flow.notifications import resolve, safe_notice
from netcontrol.incidents import open_incident
from netcontrol.models import CollectorAgent, DeviceLog, DeviceSample, DiscoveredHost, NetworkAsset

AGENT_SILENCE = timedelta(minutes=5)


def check_silence(now=None):
    """Falta de dados é registrada à parte: não comprova queda do equipamento."""
    now = now or timezone.now()
    candidates = NetworkAsset.objects.filter(enabled=True, last_checked__isnull=False).exclude(protocol='none')
    for asset_id in candidates.values_list('pk', flat=True):
        with transaction.atomic():
            asset = candidates.order_by('pk').select_for_update().filter(pk=asset_id).first()
            if asset and now - asset.last_checked > asset.tolerance:
                open_incident(asset, 'no_data', asset.last_checked, f'{asset.name}: nenhuma coleta recebida dentro do intervalo esperado.')
    for agent in CollectorAgent.objects.filter(Q(can_ingest=True) | Q(device__enabled=True), last_seen__isnull=False).select_related('api_key'):
        key = f'netcontrol:agent:{agent.pk}'
        if agent.api_key.enabled and now - agent.last_seen > AGENT_SILENCE:
            safe_notice(key, f'Agente de rede sem contato: {agent.name}',
                        'O agente do servidor parou de enviar CPU, memória e disco. A verificação de rede continua.' if agent.device_id else
                        'O coletor local parou de enviar dados. Verifique o computador, a internet e o serviço do agente. '
                        'O estado dos equipamentos é desconhecido enquanto isso.', now)
        else:
            resolve(key, now)


def prune(now=None):
    """Remove coletas brutas antigas; os consolidados do SLA permanecem."""
    now = now or timezone.now()
    # Samples are accepted up to 30 days late, so the raw base must outlive that.
    days = max(32, int(os.getenv('NETCONTROL_RAW_DAYS', '35')))
    DeviceSample.objects.filter(collected_at__lt=now - timedelta(days=days)).delete()
    DiscoveredHost.objects.filter(last_seen__lt=now - timedelta(days=30), ignored=False).delete()
    DeviceLog.objects.filter(logged_at__lt=now - timedelta(days=93)).delete()


class Command(BaseCommand):
    help = 'Detecta falta de coleta, avisa sobre agentes parados e aplica a retenção.'

    def handle(self, *args, **options):
        check_silence()
        prune()
