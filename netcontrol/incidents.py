"""Incidentes de rede: registro, auditoria e avisos já existentes no GesTi."""
from datetime import timedelta

from flow.notifications import resolve as resolve_notice, safe_notice

from .audit import record
from .models import NetworkIncident

LABELS = dict(NetworkIncident.KINDS)
# A replayed offline queue must not trigger messages about old, finished events.
NOTICE_WINDOW = timedelta(minutes=30)


def notice_key(asset, kind, interface=None):
    return f'netcontrol:{kind}:{asset.pk}' + (f':{interface.pk}' if interface else '')


def current(asset, kind, interface=None):
    return NetworkIncident.objects.filter(asset=asset, kind=kind, interface=interface, resolved_at__isnull=True).first()


def open_incident(asset, kind, at, detail, interface=None):
    item = current(asset, kind, interface)
    if item:
        return item
    item = NetworkIncident.objects.create(asset=asset, interface=interface, kind=kind, opened_at=at, detail=detail[:250])
    record('netcontrol_incident_open', item, {'equipamento': asset.name, 'tipo': LABELS[kind], 'detalhe': item.detail}, 'coletor de rede')
    return item


def close_incident(asset, kind, at, interface=None):
    item = current(asset, kind, interface)
    if item:
        item.resolved_at = max(at, item.opened_at)
        item.save(update_fields=['resolved_at'])
        record('netcontrol_incident_resolved', item, {'equipamento': asset.name, 'tipo': LABELS[kind],
               'duracao_segundos': round(item.seconds)}, 'coletor de rede')
        resolve_notice(notice_key(asset, kind, interface))
    return item


def notify(asset, kind, at, now, reason, interface=None):
    if now - at > NOTICE_WINDOW:
        return
    company = f' · {asset.company.code}' if asset.company_id else ''
    safe_notice(notice_key(asset, kind, interface), f'{LABELS[kind]}: {asset.name}{company}', reason, now)
