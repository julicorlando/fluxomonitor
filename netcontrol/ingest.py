"""Validação e gravação de coletas de rede. Usado pela API e pelo coletor central."""
import hashlib
import ipaddress
import json
import re
import uuid
from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from flow.services import ZONE

from .attention import review
from .availability import rebuild_hours
from .incidents import close_incident, current, notify, open_incident
from . import printers, providers, schedule
from .models import DeviceLog, DeviceSample, DiscoveredHost, Interface, InterfaceDaily, MacTable, NetworkAsset

MAX_SAMPLES = 100
MAX_INTERFACES = 512
FUTURE = timedelta(minutes=5)
MAX_AGE = timedelta(days=30)
BIG = 2 ** 63 - 1
MAX_ERRORS = 10 ** 12
STRIKES = 3
LOSS_LIMIT = 20


class SampleError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def bad(message):
    return SampleError('invalid', message)


def number(source, key, low, high, integer=False):
    value = source.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int if integer else (int, float)) or not low <= value <= high:
        raise bad(f'{key} fora do formato ou limite')
    return value


def text(source, key, limit, required=False):
    value = source.get(key)
    if value is None or value == '':
        if required:
            raise bad(f'{key} obrigatório')
        return ''
    if not isinstance(value, str):
        raise bad(f'{key} deve ser texto')
    # PostgreSQL rejects NUL and lone surrogates; other controls break logs.
    value = value.encode('utf-8', 'replace').decode()
    return re.sub(r'[\x00-\x1f\x7f]', ' ', value).strip()[:limit]


def flag(source, key):
    value = source.get(key)
    if value is not None and not isinstance(value, bool):
        raise bad(f'{key} deve ser booleano')
    return value


def section(source, key, kind, limit=None):
    value = source.get(key)
    if value is None:
        return kind()
    if not isinstance(value, kind):
        raise bad(f'{key} em formato inválido')
    if limit is not None and len(value) > limit:
        raise bad(f'{key} excede {limit} itens')
    if kind is list and not all(isinstance(item, dict) for item in value):
        raise bad(f'{key} deve conter objetos')
    return value


def stamp(source, key):
    value = source.get(key)
    try:
        parsed = parse_datetime(value) if isinstance(value, str) else None
    except ValueError:
        parsed = None
    if parsed is None or timezone.is_naive(parsed):
        raise bad(f'{key} deve ser data e hora com fuso')
    return parsed


def clean_sample(raw, now):
    """Converte o JSON recebido em um dicionário com campos conhecidos."""
    if not isinstance(raw, dict):
        raise bad('coleta deve ser objeto')
    try:
        event_id = uuid.UUID(raw['event_id'])
    except (KeyError, ValueError, TypeError, AttributeError):
        raise bad('event_id deve ser UUID') from None
    at = stamp(raw, 'collected_at')
    if at > now + FUTURE:
        raise SampleError('future', 'collected_at está no futuro')
    if at < now - MAX_AGE:
        raise SampleError('expired', 'collected_at excede 30 dias')
    checks, system, dhcp = (section(raw, key, dict) for key in ('checks', 'system', 'dhcp'))
    data = {
        'event_id': event_id, 'collected_at': at,
        'checks': {key: flag(checks, key) for key in ('icmp', 'web', 'management')},
        'latency_ms': number(checks, 'latency_ms', 0, 60000),
        'packet_loss': number(checks, 'packet_loss', 0, 100),
        'error': text(checks, 'error', 200),
        'system': {
            'uptime_seconds': number(system, 'uptime_seconds', 0, BIG, True),
            'cpu_percent': number(system, 'cpu_percent', 0, 100),
            'memory_percent': number(system, 'memory_percent', 0, 100),
            'temperature_c': number(system, 'temperature_c', -100, 300),
            'voltage_v': number(system, 'voltage_v', 0, 1000),
            'version': text(system, 'version', 60), 'model': text(system, 'model', 120),
        },
        'interfaces': [], 'logs': [],
    }
    seen = set()
    for item in section(raw, 'interfaces', list, MAX_INTERFACES):
        index = number(item, 'index', 1, 2147483647, True)
        if index is None or index in seen:
            raise bad('interfaces exigem index único')
        seen.add(index)
        if item.get('status') not in ('online', 'offline', 'unknown'):
            raise bad('status da interface inválido')
        data['interfaces'].append({
            'index': index, 'name': text(item, 'name', 120, True), 'status': item['status'],
            'physical': flag(item, 'physical') is not False, 'mac': text(item, 'mac', 32),
            **{key: number(item, key, 0, BIG, True) for key in ('speed_bps', 'rx_bps', 'tx_bps')},
            'errors': number(item, 'errors', 0, MAX_ERRORS, True) or 0, 'crc_errors': number(item, 'crc_errors', 0, MAX_ERRORS, True) or 0,
        })
    if dhcp:
        data['dhcp'] = {
            'total': number(dhcp, 'total', 0, 1000000, True), 'bound': number(dhcp, 'bound', 0, 1000000, True),
            'critical': [{key: text(lease, key, 80) for key in ('address', 'mac', 'host', 'comment', 'status')}
                         for lease in section(dhcp, 'critical', list, 50)]}
    data['services'] = [{'port': number(i, 'port', 1, 65535, True), 'ok': flag(i, 'ok') is True} for i in section(raw, 'services', list, 10)]
    data['hosts'] = {}
    for item in section(raw, 'hosts', list, 1000):
        mac = text(item, 'mac', 17, True).upper()
        try:
            address = str(ipaddress.ip_address(text(item, 'ip', 45, True)))
        except ValueError:
            continue
        if re.fullmatch(r'(?:[0-9A-F]{2}:){5}[0-9A-F]{2}', mac):
            data['hosts'][mac] = {'ip': address, **{key: text(item, key, 80) for key in ('name', 'interface', 'platform')}}
    if raw.get('wan') is not None:
        data['wan'] = [{'ip': text(i, 'ip', 45, True), 'remote': text(i, 'remote', 45), 'interface': text(i, 'interface', 120, True),
                        'up': flag(i, 'up') is True, 'active': flag(i, 'active') is True} for i in section(raw, 'wan', list, 200)]
    if raw.get('present') is not None:
        data['present'] = [{'mac': text(i, 'mac', 17, True).upper(), 'seen': flag(i, 'seen') is True} for i in section(raw, 'present', list, 500)]
    if raw.get('macs') is not None:
        data['macs'] = {}
        for item in section(raw, 'macs', list, 3000):
            mac = text(item, 'mac', 17, True).upper()
            if re.fullmatch(r'(?:[0-9A-F]{2}:){5}[0-9A-F]{2}', mac):
                data['macs'][mac] = text(item, 'port', 120, True)
    if raw.get('printer') is not None:
        data['printer'] = clean_printer(section(raw, 'printer', dict))
    for entry in section(raw, 'logs', list, 50):
        logged = stamp(entry, 'at')
        if logged < now - MAX_AGE:
            continue
        logged = min(logged, now)
        data['logs'].append({'at': logged, 'topics': text(entry, 'topics', 80), 'message': text(entry, 'message', 250, True)})
    return data


def clean_printer(raw):
    state, errors = raw.get('state'), raw.get('errors') or []
    if not isinstance(state, str) or state not in printers.STATES:
        raise bad('state da impressora inválido')
    if not isinstance(errors, list) or not all(isinstance(e, str) and e in printers.ERRORS for e in errors):
        raise bad('errors da impressora inválido')

    def level(item):
        if item.get('status') not in ('measured', 'some', 'empty', 'unknown'):
            raise bad('status do suprimento inválido')
        return {'name': text(item, 'name', 120, True), 'percent': number(item, 'percent', 0, 100), 'status': item['status']}
    return {
        'state': state, 'errors': [e for e in printers.ERRORS if e in errors], 'pages': number(raw, 'pages', 0, BIG, True),
        'supplies': [{**level(i), 'color': text(i, 'color', 30), 'toner': flag(i, 'toner') is True} for i in section(raw, 'supplies', list, 40)],
        'trays': [{**level(i), 'media': text(i, 'media', 60)} for i in section(raw, 'trays', list, 20)],
        'alerts': [{'critical': flag(i, 'critical') is True, 'message': text(i, 'message', 200, True)} for i in section(raw, 'alerts', list, 30)]}


def availability_state(checks, protocol=''):
    """Indisponível exige evidência: falha de credencial sozinha não derruba o SLA."""
    if protocol in ('rdp', 'presence') and checks['management'] is not None:
        # A server that answers ping without remote desktop is useless to its users.
        return 'up' if checks['management'] else 'down'
    if any(checks.values()):
        return 'up'
    if checks['icmp'] is False or (checks['web'] is False and checks['management'] is False):
        return 'down'
    return 'unknown'


def digest_of(raw):
    return hashlib.sha256(json.dumps(raw, sort_keys=True, default=str).encode()).hexdigest()


def record_sample(asset_id, data, digest, agent=None, now=None):
    """Grava uma coleta validada. Retorna False quando ela já existia."""
    now = now or timezone.now()
    with transaction.atomic():
        asset = NetworkAsset.objects.select_for_update(of=('self',)).select_related('company').get(pk=asset_id)
        at, state = data['collected_at'], availability_state(data['checks'], asset.protocol)
        ports = [i for i in data['interfaces'] if i['physical']]
        totals = {key: sum(i[key] or 0 for i in ports) if any(i[key] is not None for i in ports) else None for key in ('rx_bps', 'tx_bps')}
        totals = {key: value if value is None else min(value, BIG) for key, value in totals.items()}
        public = {'checks': data['checks'], 'error': data['error'], 'system': data['system']}
        for key in ('dhcp', 'printer', 'services'):
            if data.get(key):
                public[key] = data[key]
        sample, created = DeviceSample.objects.get_or_create(asset=asset, event_id=data['event_id'], defaults={
            'digest': digest, 'agent': agent, 'collected_at': at, 'received_at': now, 'state': state,
            'latency_ms': data['latency_ms'], 'packet_loss': data['packet_loss'], 'data': public, **totals})
        if not created:
            if sample.digest != digest:
                raise SampleError('conflict', 'event_id já existe com conteúdo diferente')
            return False
        latest = asset.last_checked is None or at > asset.last_checked
        save_interfaces(asset, data['interfaces'], at, latest, now)
        DeviceLog.objects.bulk_create([DeviceLog(asset=asset, logged_at=e['at'], topics=e['topics'], message=e['message'],
            digest=digest_of([e['at'].isoformat(), e['topics'], e['message']])) for e in data['logs']], ignore_conflicts=True)
        save_hosts(asset, data['hosts'], at)
        if latest and 'macs' in data:
            MacTable.objects.update_or_create(asset=asset, defaults={'macs': data['macs'], 'read_at': at})
        if latest:
            update_live_state(asset, data, public, totals, state, now)
        return True


def save_hosts(asset, hosts, at):
    if not hosts:
        return
    known = {h.mac: h for h in asset.discovered.filter(mac__in=hosts)}
    changed = []
    for mac, values in hosts.items():
        row = known.get(mac)
        if row and row.last_seen < at:
            for key, value in values.items():
                setattr(row, key, value or getattr(row, key))
            row.last_seen = at
            changed.append(row)
    DiscoveredHost.objects.bulk_create([DiscoveredHost(asset=asset, mac=mac, first_seen=at, last_seen=at, **values)
                                        for mac, values in hosts.items() if mac not in known], ignore_conflicts=True)
    DiscoveredHost.objects.bulk_update(changed, ['ip', 'name', 'interface', 'platform', 'last_seen'], batch_size=300)


def save_interfaces(asset, items, at, latest, now):
    if not items:
        return
    known = {i.index: i for i in asset.interfaces.all()}
    Interface.objects.bulk_create([Interface(asset=asset, index=i['index'], name=i['name'], physical=i['physical'], last_seen=at)
                                   for i in items if i['index'] not in known])
    previous = {index: row.status for index, row in known.items()}
    known = {i.index: i for i in asset.interfaces.all()}
    day = at.astimezone(ZONE).date()
    days = {d.interface_id: d for d in InterfaceDaily.objects.filter(interface__asset=asset, day=day)}
    fresh, changed = [], []
    for item in items:
        port = known[item['index']]
        dropped = latest and previous.get(item['index']) == 'online' and item['status'] == 'offline'
        daily = days.get(port.pk)
        if item['physical'] and (dropped or item['errors'] or item['crc_errors'] or item['rx_bps'] or item['tx_bps']):
            (changed if daily else fresh).append(daily := daily or InterfaceDaily(interface=port, day=day))
            for key, peak in (('rx_bps', 'rx_peak'), ('tx_bps', 'tx_peak')):
                if item[key] is not None:
                    setattr(daily, peak, max(item[key], getattr(daily, peak) or 0))
            daily.errors += item['errors']
            daily.crc_errors += item['crc_errors']
            daily.drops += dropped
        if not latest:
            continue
        if previous.get(item['index']) != item['status']:
            port.changed_at = at
        for key in ('name', 'status', 'speed_bps', 'mac', 'physical', 'rx_bps', 'tx_bps'):
            setattr(port, key, item[key])
        port.last_seen = at
        if port.critical and item['status'] == 'offline':
            reason = f'{asset.name} ({asset.ip}): porta {port.name} sem link.'
            open_incident(asset, 'port_down', at, reason, port)
            notify(asset, 'port_down', at, now, reason, port)
        elif item['status'] == 'online':
            close_incident(asset, 'port_down', at, port)
    InterfaceDaily.objects.bulk_create(fresh)
    InterfaceDaily.objects.bulk_update(changed, ['rx_peak', 'tx_peak', 'errors', 'crc_errors', 'drops'])
    if latest:
        reported = {i['index'] for i in items}
        Interface.objects.bulk_update([p for p in known.values() if p.index in reported],
            ['name', 'status', 'speed_bps', 'mac', 'physical', 'rx_bps', 'tx_bps', 'changed_at', 'last_seen'])
        # Ports no longer reported must not keep showing an old "online".
        asset.interfaces.exclude(index__in=reported).exclude(status='unknown').update(status='unknown', rx_bps=None, tx_bps=None)


def end_at_closing(asset, kind, at):
    item = current(asset, kind)
    if item:
        close_incident(asset, kind, min(at, schedule.closing(asset, item.opened_at)) if asset.has_schedule else at)


def update_live_state(asset, data, public, totals, state, now):
    at = data['collected_at']
    asset.last_checked = at
    asset.last_error = data['error']
    asset.last_status = {'up': 'degraded' if data['checks']['management'] is False else 'online',
                         'down': 'offline', 'unknown': 'error'}[state]
    # Only the newest reading matters, so addresses stay out of the stored samples.
    asset.snapshot = {**public, **{key: data[key] for key in ('wan', 'present') if key in data}, 'latency_ms': data['latency_ms'], 'packet_loss': data['packet_loss'], **totals}
    close_incident(asset, 'no_data', at)
    if state == 'down' and not schedule.is_open(asset, at):
        # Switched off after hours: nothing to report, and what was open ends with the working day.
        asset.last_status, asset.last_error, asset.failure_streak, asset.quality_streak = 'closed', '', 0, 0
        for kind in ('offline', 'quality', 'attention'):
            end_at_closing(asset, kind, at)
    elif state == 'down':
        asset.failure_streak += 1
        incident = open_incident(asset, 'offline', at, f'{asset.name} ({asset.ip}): {data["error"]}.' if asset.protocol in ('rdp', 'presence') and data['error']
                                 else f'{asset.name} ({asset.ip}) não respondeu às verificações de rede.')
        # One failed round is recorded; a message waits for the confirmation.
        if asset.failure_streak >= 2:
            notify(asset, 'offline', at, now, f'{incident.detail} Sem resposta desde {incident.opened_at.astimezone(ZONE):%d/%m/%Y %H:%M} (Brasília).')
    elif state == 'up':
        asset.failure_streak = 0
        end_at_closing(asset, 'offline', at)
        slow = bool(asset.latency_alert_ms and (data['latency_ms'] or 0) >= asset.latency_alert_ms)
        lossy = (data['packet_loss'] or 0) >= LOSS_LIMIT and data['checks']['icmp'] is not False
        if slow or lossy:
            asset.quality_streak += 1
            if asset.quality_streak >= STRIKES:
                reason = f'{asset.name} ({asset.ip}): latência {data["latency_ms"] or 0:.0f} ms e perda {data["packet_loss"] or 0:.0f}% em {STRIKES} coletas seguidas.'
                open_incident(asset, 'quality', at, reason)
                notify(asset, 'quality', at, now, reason)
        else:
            asset.quality_streak = 0
            close_incident(asset, 'quality', at)
    if 'wan' in data:
        providers.update(asset, data['wan'], at, now)
    if 'printer' in data:
        printers.update_incidents(asset, data['printer'], at, now)
    if state == 'up':
        review(asset, at, now)
    asset.save(update_fields=['attention_streak', 'last_checked', 'last_error', 'last_status', 'snapshot', 'failure_streak', 'quality_streak'])


def finish_batch(stamps, now=None):
    """Consolida uma vez por lote; `stamps` é {asset_id: [collected_at, ...]}."""
    for asset_id in sorted(stamps):
        with transaction.atomic():
            rebuild_hours(NetworkAsset.objects.select_for_update().get(pk=asset_id), stamps[asset_id], now)
    if MacTable.objects.filter(asset__in=list(stamps), read_at__gte=(now or timezone.now()) - FUTURE).exists():
        from .autolink import safe_sync
        safe_sync()
