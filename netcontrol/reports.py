"""Relatório executivo de disponibilidade: tela, impressão e CSV."""
import csv
from collections import defaultdict
from datetime import date, timedelta

from django.contrib.auth.decorators import login_required
from django.db.models import Max, Min, Q, Sum
from django.http import HttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache

from flow.services import ZONE

from . import access
from .availability import day_bounds, percent
from .models import HourlyStat, InterfaceDaily, NetworkIncident
from .schedule import relevant, seconds

MAX_DAYS = 93


def duration(seconds):
    minutes = round(seconds / 60)
    if seconds and not minutes:
        return f'{round(seconds)} s'
    days, rest = divmod(minutes, 1440)
    hours, minutes = divmod(rest, 60)
    return ' '.join(p for p in (f'{days} d' if days else '', f'{hours} h' if hours else '', f'{minutes} min' if minutes or not (days or hours) else '') if p)


def rate(bps):
    if bps is None:
        return '—'
    for size, unit in ((1e9, 'Gbps'), (1e6, 'Mbps'), (1e3, 'kbps')):
        if bps >= size:
            return f'{bps / size:.1f} {unit}'.replace('.', ',')
    return f'{bps} bps'


def clip(item, begin, limit):
    """Duração da ocorrência no período; nas quedas, só dentro do horário de funcionamento."""
    start, end = max(item.opened_at, begin), min(item.resolved_at or limit, limit)
    return seconds(item.asset, start, end) if item.kind == 'offline' else max(0, (end - start).total_seconds())


def build(assets, start, end, now=None):
    now = now or timezone.now()
    begin, finish = day_bounds(start, end)
    limit = min(finish, now)
    assets = list(assets)
    ids = [a.pk for a in assets]
    first = dict(HourlyStat.objects.filter(asset__in=ids).values_list('asset_id').annotate(Min('hour')))
    per_asset, by_day, by_hour = defaultdict(list), {}, [0.0] * 24
    day = start
    while day <= end:
        by_day[day] = [0.0, 0.0]
        day += timedelta(days=1)
    for stat in HourlyStat.objects.filter(asset__in=ids, hour__gte=begin, hour__lt=finish).order_by('hour').iterator(chunk_size=2000):
        per_asset[stat.asset_id].append(stat)
        local = stat.hour.astimezone(ZONE)
        by_day[local.date()][0] += stat.up_seconds
        by_day[local.date()][1] += stat.down_seconds
        by_hour[local.hour] += stat.down_seconds
    incidents = relevant(NetworkIncident.objects.filter(asset__in=ids, opened_at__lt=limit).filter(
        Q(resolved_at__isnull=True) | Q(resolved_at__gt=begin)).select_related('asset__company', 'interface').order_by('-opened_at', '-pk'), now)
    outages, falls_by_hour = defaultdict(list), [0] * 24
    for item in incidents:
        item.clipped = clip(item, begin, limit)
        item.duration = duration(item.clipped)
        if item.kind == 'offline':
            outages[item.asset_id].append(item)
            if item.opened_at >= begin:
                falls_by_hour[item.opened_at.astimezone(ZONE).hour] += 1
    ports = list(InterfaceDaily.objects.filter(interface__asset__in=ids, interface__physical=True, day__range=(start, end))
        .values('interface_id', 'interface__name', 'interface__critical', 'interface__status', 'interface__speed_bps',
                'interface__asset_id', 'interface__asset__name')
        .annotate(errors=Sum('errors'), crc=Sum('crc_errors'), drops=Sum('drops'), rx=Max('rx_peak'), tx=Max('tx_peak')))
    port_totals = defaultdict(lambda: [0, 0])
    for port in ports:
        port['rx_label'], port['tx_label'] = rate(port['rx']), rate(port['tx'])
        port_totals[port['interface__asset_id']][0] += port['errors'] + port['crc']
        port_totals[port['interface__asset_id']][1] += port['drops']
    ports.sort(key=lambda p: (-(p['errors'] + p['crc']), -p['drops'], -max(p['rx'] or 0, p['tx'] or 0)))
    rows = []
    for asset in assets:
        stats = per_asset[asset.pk]
        up, down = sum(s.up_seconds for s in stats), sum(s.down_seconds for s in stats)
        since = max(begin, first[asset.pk]) if asset.pk in first else None
        expected = seconds(asset, since, limit) if since else 0
        falls = outages[asset.pk]
        solved = [i.clipped for i in falls if i.resolved_at and i.resolved_at <= limit]
        latency_n = sum(s.latency_count for s in stats)
        peak = {}
        for key in ('rx_peak', 'tx_peak'):
            best = max((s for s in stats if getattr(s, key) is not None), key=lambda s: getattr(s, key), default=None)
            peak[key] = (getattr(best, key), best.hour.astimezone(ZONE)) if best else (None, None)
        available = percent(up, down)
        rows.append({
            'asset': asset, 'up': up, 'down': down, 'availability': available, 'downtime': duration(down),
            'met': None if available is None else available >= asset.sla_target,
            'coverage': min(100, int((up + down) / expected * 1000) / 10) if expected else None,
            'falls': len(falls), 'longest': duration(max((i.clipped for i in falls), default=0)),
            'mttr': duration(sum(solved) / len(solved)) if solved else '—',
            'latency': round(sum(s.latency_sum for s in stats) / latency_n, 1) if latency_n else None,
            'latency_max': max((s.latency_max for s in stats if s.latency_max is not None), default=None),
            'rx': rate(peak['rx_peak'][0]), 'rx_at': peak['rx_peak'][1], 'tx': rate(peak['tx_peak'][0]), 'tx_at': peak['tx_peak'][1],
            'rx_bps': peak['rx_peak'][0], 'tx_bps': peak['tx_peak'][0],
            'port_errors': port_totals[asset.pk][0], 'port_drops': port_totals[asset.pk][1]})
    rows.sort(key=lambda r: (r['availability'] is None, r['availability'] or 0, r['asset'].name))
    up, down = sum(r['up'] for r in rows), sum(r['down'] for r in rows)
    measured = [r for r in rows if r['availability'] is not None]
    worst_hour = max(by_hour) or 1
    return {
        'rows': rows, 'incidents': incidents, 'ports': ports,
        'availability': percent(up, down), 'downtime': duration(down), 'measured': len(measured), 'total': len(rows),
        'met': sum(bool(r['met']) for r in measured), 'falls': sum(r['falls'] for r in rows),
        'port_drops': sum(r['port_drops'] for r in rows), 'port_errors': sum(r['port_errors'] for r in rows),
        'low_coverage': [r for r in rows if r['coverage'] is None or r['coverage'] < 95],
        'worst': next((r for r in rows if r['down']), None),
        'days': [{'day': d, 'availability': percent(*v), 'down': v[1], 'downtime': duration(v[1])} for d, v in by_day.items()],
        'hours': [{'hour': h, 'falls': falls_by_hour[h], 'down': by_hour[h], 'downtime': duration(by_hour[h]),
                   'height': max(2, round(by_hour[h] / worst_hour * 100)) if by_hour[h] else 0} for h in range(24)],
    }


def safe(value):
    """Mesma proteção contra fórmulas da exportação de chamados."""
    if value is None:
        return ''
    if isinstance(value, float):
        return str(value).replace('.', ',')
    value = str(value)
    return "'" + value if value.lstrip().startswith(('=', '+', '-', '@', '\t', '\r')) else value


def moment(value):
    return value.astimezone(ZONE).strftime('%d/%m/%Y %H:%M') if value else ''


def export(data, section, start, end):
    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="rede-{section}-{start:%Y%m%d}-{end:%Y%m%d}.csv"'
    response['Cache-Control'] = 'private, no-store'
    response.write('\ufeff')
    writer = csv.writer(response, delimiter=';')

    def row(*values):
        writer.writerow([safe(v) for v in values])
    if section == 'quedas':
        row('Equipamento', 'Empresa', 'Tipo', 'Porta', 'Início', 'Fim', 'Minutos no período', 'Detalhe')
        for i in data['incidents']:
            row(i.asset.name, i.asset.company, i.get_kind_display(), i.interface.name if i.interface else '', moment(i.opened_at),
                moment(i.resolved_at) or 'Em aberto', round(i.clipped / 60, 1), i.detail)
    elif section == 'portas':
        row('Equipamento', 'Porta', 'Crítica', 'Erros', 'Erros CRC', 'Quedas de link', 'Pico RX (Mbps)', 'Pico TX (Mbps)')
        for p in data['ports']:
            row(p['interface__asset__name'], p['interface__name'], 'Sim' if p['interface__critical'] else 'Não', p['errors'], p['crc'], p['drops'],
                *(None if p[k] is None else round(p[k] / 1e6, 2) for k in ('rx', 'tx')))
    else:
        row('Equipamento', 'Empresa', 'Local', 'IP', 'Criticidade', 'Disponibilidade (%)', 'Meta (%)', 'Dentro da meta', 'Indisponível (min)',
            'Quedas', 'Cobertura da coleta (%)', 'Latência média (ms)', 'Latência máxima (ms)', 'Pico RX (Mbps)', 'Horário pico RX',
            'Pico TX (Mbps)', 'Horário pico TX', 'Erros nas portas', 'Quedas de link')
        for r in data['rows']:
            a = r['asset']
            row(a.name, a.company, a.location, a.ip, a.get_criticality_display(), r['availability'], float(a.sla_target),
                {True: 'Sim', False: 'Não', None: 'Sem dados'}[r['met']], round(r['down'] / 60, 1), r['falls'],
                None if r['coverage'] is None else float(r['coverage']), r['latency'], r['latency_max'],
                *(v for k in ('rx', 'tx') for v in (None if r[k + '_bps'] is None else round(r[k + '_bps'] / 1e6, 2), moment(r[k + '_at']))),
                r['port_errors'], r['port_drops'])
    return response


@login_required
@never_cache
def report_page(request):
    today = timezone.localdate()
    visible = access.visible_assets(request.user)
    error, assets = None, visible
    try:
        end = date.fromisoformat(request.GET.get('end') or str(today))
        start = date.fromisoformat(request.GET.get('start') or str(end - timedelta(days=29)))
        if end < start or (end - start).days >= MAX_DAYS or end > today:
            raise ValueError
        device = int(request.GET['device']) if request.GET.get('device') else None
    except (ValueError, OverflowError):
        error, start, end, device = f'Filtro inválido. Use até {MAX_DAYS} dias, sem datas futuras.', today, today, None
        assets = visible.none()
    company = request.GET.get('company', '')
    if company:
        assets = assets.filter(company__code=company)
    if device:
        assets = assets.filter(pk=device)
    data = build(assets, start, end)
    section = request.GET.get('format')
    if section == 'csv' and not error:
        name = request.GET.get('section')
        return export(data, name if name in ('quedas', 'portas') else 'resumo', start, end)
    query = request.GET.copy()
    for key in ('format', 'section'):
        query.pop(key, None)
    query['format'] = 'csv'
    selected = next((a for a in visible if a.pk == device), None) if device else None
    return render(request, 'netcontrol/reports.html', {
        **data, 'error': error, 'start': start, 'end': end, 'company': company, 'device': device, 'selected': selected,
        'companies': access.companies(request.user), 'devices': visible.order_by('company__code', 'name'),
        'csv_query': query.urlencode(), 'generated_at': timezone.localtime(), 'shown_incidents': data['incidents'][:60],
        'shown_ports': data['ports'][:20]}, status=400 if error else 200)
