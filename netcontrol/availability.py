"""Disponibilidade (SLA) calculada somente sobre tempo realmente observado.

Cada coleta vale até a coleta seguinte, limitada à tolerância do equipamento.
O tempo sem coleta não conta como disponível nem como indisponível: aparece
separado, como cobertura, para que uma queda do agente não distorça o SLA.
"""
from datetime import datetime, time, timedelta, timezone as dt_timezone

from django.utils import timezone

from flow.services import ZONE

from .models import DeviceSample, HourlyStat

HOUR = timedelta(hours=1)


def floor_hour(value):
    return value.astimezone(dt_timezone.utc).replace(minute=0, second=0, microsecond=0)


def rebuild_hours(asset, stamps, now=None):
    """Recalcula as horas afetadas por coletas novas, em qualquer ordem de chegada."""
    now = now or timezone.now()
    tolerance = asset.tolerance
    hours = {}
    for stamp in stamps:
        hour = floor_hour(stamp - tolerance)
        while hour <= stamp + tolerance:
            hours.setdefault(hour, HourlyStat(asset=asset, hour=hour))
            hour += HOUR
    if not hours:
        return
    rows = list(DeviceSample.objects.filter(asset=asset, collected_at__gte=min(hours) - tolerance,
                collected_at__lt=max(hours) + HOUR + tolerance).order_by('collected_at', 'pk')
                .values_list('collected_at', 'state', 'latency_ms', 'packet_loss', 'rx_bps', 'tx_bps'))
    for position, (start, state, latency, loss, rx, tx) in enumerate(rows):
        following = rows[position + 1][0] if position + 1 < len(rows) else now
        end = min(following, start + tolerance, now)
        stat = hours.get(floor_hour(start))
        if stat:
            stat.samples += 1
            if latency is not None:
                stat.latency_sum += latency
                stat.latency_count += 1
                stat.latency_max = max(latency, stat.latency_max or 0)
            if loss is not None:
                stat.loss_sum += loss
                stat.loss_count += 1
            if rx is not None:
                stat.rx_peak = max(rx, stat.rx_peak or 0)
            if tx is not None:
                stat.tx_peak = max(tx, stat.tx_peak or 0)
        if state == 'unknown':
            continue
        hour = floor_hour(start)
        while hour < end:
            stat = hours.get(hour)
            seconds = (min(end, hour + HOUR) - max(start, hour)).total_seconds()
            if stat and seconds > 0:
                if state == 'up':
                    stat.up_seconds += seconds
                else:
                    stat.down_seconds += seconds
            hour += HOUR
    fields = [f.name for f in HourlyStat._meta.concrete_fields if f.name not in ('id', 'asset', 'hour')]
    useful = [s for s in hours.values() if s.samples or s.up_seconds or s.down_seconds]
    HourlyStat.objects.bulk_create(useful, update_conflicts=True, unique_fields=['asset', 'hour'], update_fields=fields)


def percent(up, down):
    """Trunca em vez de arredondar: 99,996% nunca vira 100% com queda registrada."""
    measured = up + down
    return int(up / measured * 10000) / 100 if measured else None


def day_bounds(start, end):
    return (datetime.combine(start, time.min, ZONE), datetime.combine(end + timedelta(days=1), time.min, ZONE))
