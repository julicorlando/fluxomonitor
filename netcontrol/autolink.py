"""Liga cada equipamento à porta em que o MAC dele aparece, sem cadastro manual."""
import logging
from collections import Counter

from django.db import transaction

from . import discovery
from .audit import record
from .models import Interface, MacTable, NetworkAsset, NetworkLink

log = logging.getLogger(__name__)
WHO = 'detecção automática'


def describe(link):
    return {'equipamento': link.target.name, 'ligado_em': link.source.name, 'porta': link.source_interface.name if link.source_interface else '', 'evidencia': link.get_evidence_display()}


def certain(asset, place, shared):
    """Sozinho na porta. No ponto de acesso, os outros MACs são os celulares ligados nele."""
    return not place['others'] or asset.kind == 'ap' and shared[place['device'].pk, place['port']] == 1


def settled(link, mac, place, tables, uplinks):
    """Evita ficar trocando de porta: a atual vale enquanto o MAC estiver nela e não houver indício bem melhor."""
    if not link.source_interface:
        return False
    key = (link.source_id, link.source_interface.name)
    macs = tables.get(link.source_id, {})
    if key in uplinks or macs.get(mac) != key[1]:
        return False
    others = Counter(macs.values())[key[1]] - 1
    return key == (place['device'].pk, place['port']) or place['others'] * 2 >= others


@transaction.atomic
def sync():
    everything = NetworkAsset.objects.all()
    items = list(everything.filter(enabled=True, auto_link=True, ip__isnull=False).exclude(kind__in=('router', 'switch')))
    macs = discovery.macs_of(items, everything)
    found = discovery.origins(everything)
    places = {pk: found[mac] for pk, mac in macs.items() if mac in found}
    shared = Counter((p['device'].pk, p['port']) for p in places.values())
    tables, uplinks = {t.asset_id: t.macs for t in MacTable.objects.all()}, discovery.uplink_ports()
    ports = {(p.asset_id, p.name): p for p in Interface.objects.filter(asset__in={key[0] for key in shared})}
    manual = {pk for pair in NetworkLink.objects.filter(automatic=False).exclude(source__kind__in=('router', 'switch'), target__kind__in=('router', 'switch'))
              .values_list('source_id', 'target_id') for pk in pair}
    current = {}
    for link in NetworkLink.objects.select_for_update(of=('self',)).filter(automatic=True).select_related('source', 'target', 'source_interface'):
        # What a person registered always wins over the detection.
        if link.target_id in manual:
            record('delete', link, describe(link), WHO)
            link.delete()
        else:
            current[link.target_id] = link
    for asset in items:
        place = places.get(asset.pk)
        # Not seen now (switched off): the last known port stays.
        if not place or asset.pk in manual:
            continue
        port, link = ports.get((place['device'].pk, place['port'])), current.get(asset.pk)
        if not port:
            continue
        evidence = 'detected' if certain(asset, place, shared) else 'inferred'
        if not link:
            link = NetworkLink.objects.create(source=place['device'], source_interface=port, target=asset, evidence=evidence, automatic=True)
            record('create', link, describe(link), WHO)
            continue
        moved = (link.source_id, link.source_interface_id) != (port.asset_id, port.pk)
        if moved and settled(link, macs[asset.pk], place, tables, uplinks):
            continue
        if moved or link.evidence != evidence:
            before = describe(link)
            link.source, link.source_interface, link.evidence = place['device'], port, evidence
            link.save(update_fields=['source', 'source_interface', 'evidence'])
            if moved:
                record('update', link, {'antes': before, 'depois': describe(link)}, WHO)


def safe_sync():
    """Um problema aqui nunca pode parar a coleta."""
    try:
        sync()
    except Exception as error:
        log.error('Detecção de portas interrompida (%s)', type(error).__name__)
