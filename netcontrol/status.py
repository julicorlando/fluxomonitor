"""Estado atual para o painel ao vivo. Lê somente consolidados e a última coleta."""
from collections import defaultdict
from datetime import timedelta

from django.db.models import Sum
from django.utils import timezone

from flow.services import ZONE

from . import printers, providers
from .attention import issues
from .availability import percent
from .models import HourlyStat, Interface, InterfaceDaily, NetworkIncident
from .schedule import relevant

STATUS_LABELS = {'online': 'Online', 'degraded': 'Online · coleta falhou', 'offline': 'Offline', 'error': 'Falha na consulta',
                 'stale': 'Sem dados recentes', 'unknown': 'Aguardando coleta', 'disabled': 'Coleta desativada', 'closed': 'Fora do horário'}


def panel(assets, now=None):
    now = now or timezone.now()
    assets = list(assets)
    ids = [a.pk for a in assets]
    ports = defaultdict(list)
    for port in Interface.objects.filter(asset__in=ids, physical=True).order_by('asset_id', 'index'):
        ports[port.asset_id].append(port)
    today = {d.interface_id: d for d in InterfaceDaily.objects.filter(interface__asset__in=ids, day=now.astimezone(ZONE).date())}
    day = {row['asset_id']: row for row in HourlyStat.objects.filter(asset__in=ids, hour__gt=now - timedelta(hours=24))
           .values('asset_id').annotate(up=Sum('up_seconds'), down=Sum('down_seconds'))}
    incidents = relevant(NetworkIncident.objects.filter(asset__in=ids, resolved_at__isnull=True).select_related('asset__company', 'interface')[:50], now)
    rows = []
    for asset in assets:
        state = asset.live_status(now)
        current = state in ('online', 'degraded', 'offline', 'error')
        snap = asset.snapshot if current else {}
        system = snap.get('system', {})
        checks = snap.get('checks', {})
        items = [{'name': p.name, 'status': p.status if current and state != 'offline' else 'unknown', 'speed_bps': p.speed_bps, 'critical': p.critical,
                  'rx_bps': p.rx_bps, 'tx_bps': p.tx_bps,
                  'errors': today[p.pk].errors + today[p.pk].crc_errors if p.pk in today else 0,
                  'drops': today[p.pk].drops if p.pk in today else 0} for p in ports[asset.pk]]
        rows.append({
            'id': asset.pk, 'name': asset.name, 'kind': asset.kind, 'kind_label': asset.get_kind_display(), 'ip': asset.ip,
            'company': asset.company.code if asset.company_id else None, 'location': asset.location, 'protocol': asset.protocol,
            'criticality': asset.criticality, 'status': state, 'status_label': STATUS_LABELS.get(state, state),
            'last_checked': asset.last_checked.isoformat() if asset.last_checked else None,
            'error': asset.last_error if current else '',
            'latency_ms': snap.get('latency_ms'), 'packet_loss': snap.get('packet_loss'),
            'web': checks.get('web'), 'management': checks.get('management'),
            'rx_bps': snap.get('rx_bps'), 'tx_bps': snap.get('tx_bps'), 'system': system, 'dhcp': snap.get('dhcp'),
            'services': snap.get('services') or [], 'host': asset.host_data(now),
            'issues': issues(asset, now) if current and state != 'offline' else [],
            'printer': printers.describe(snap['printer']) if snap.get('printer') else None,
            'availability_24h': percent(day[asset.pk]['up'], day[asset.pk]['down']) if asset.pk in day else None,
            'ports': items})
    latencies = [r['latency_ms'] for r in rows if r['latency_ms'] is not None]
    monitored = [r for r in rows if r['status'] != 'disabled']
    all_ports = [p for r in rows for p in r['ports']]
    return {
        'devices': rows,
        'providers': providers.rows(assets, now),
        'summary': {
            'monitored': len(monitored), 'online': sum(r['status'] in ('online', 'degraded') for r in monitored),
            'offline': sum(r['status'] == 'offline' for r in monitored),
            'attention': sum(r['status'] in ('stale', 'unknown', 'error', 'degraded') for r in monitored),
            'latency_ms': round(sum(latencies) / len(latencies), 1) if latencies else None,
            'ports_up': sum(p['status'] == 'online' for p in all_ports), 'ports_total': len(all_ports),
            'ports_with_errors': sum(bool(p['errors']) for p in all_ports)},
        'incidents': [{'id': i.pk, 'device_id': i.asset_id, 'device': i.asset.name, 'company': i.asset.company.code if i.asset.company_id else None,
                       'kind': i.kind, 'label': i.get_kind_display(), 'port': i.interface.name if i.interface_id else None,
                       'detail': i.detail, 'opened_at': i.opened_at.isoformat()} for i in incidents],
        'updated_at': now.isoformat()}
