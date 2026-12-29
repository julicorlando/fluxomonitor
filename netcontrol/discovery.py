"""Aparelhos vistos pelo roteador e ainda sem cadastro no monitoramento."""
import re
from collections import Counter
from datetime import timedelta
from functools import lru_cache
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.db.models import Max
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache

from . import access
from .models import DiscoveredHost, MacTable, NetworkAsset, NetworkLink

# First match wins; checked against name, platform and manufacturer.
RULES = [('nvr', r'\bnvr|\bdvr|\bmhdx|\bnvd\b'),
         ('printer', r'print|impressora|xerox|phaser|brother|epson|lexmark|kyocera|ricoh|konica|zebra tech|\bbrn[0-9a-f]|\bnpi[0-9a-f]'),
         ('camera', r'camera|câmera|ipcam|\bvip[- ]?\d|hikvision|dahua|axis comm|vivotek|reolink'),
         ('ap', r'ubiquiti|unifi|\buap|access ?point|ruckus|\bap[- _]?\d|aruba|cambium'),
         ('router', r'mikrotik|routerboard'),
         ('switch', r'switch|\bsw[- _]?\d|\bsg[- ]?\d{4}'),
         ('server', r'server|servidor|\bsrv|vmware|proxmox|synology|qnap|supermicro')]
PORTS = {'camera': '554', 'nvr': '554'}
SEARCH_LIMIT = timedelta(minutes=2)
PAGE = ('printer', 'camera', 'nvr', 'ap', 'switch')


@lru_cache(maxsize=4096)
def vendor(prefix):
    from netaddr import EUI, AddrFormatError, NotRegisteredError
    try:
        return EUI(prefix + ':00:00:00').oui.registration().org[:60]
    except (NotRegisteredError, AddrFormatError, ValueError):
        return ''


def is_private(mac):
    """MAC sorteado pelo próprio aparelho: quase sempre celular ou notebook de visitante."""
    return bool(int(mac[:2], 16) & 2)


def guess(host, maker):
    text = f'{host.name} {host.platform} {maker}'.lower()
    return next((kind for kind, pattern in RULES if re.search(pattern, text)), 'other')


def uplink_ports():
    links = NetworkLink.objects.filter(source__kind__in=('router', 'switch'), target__kind__in=('router', 'switch')).select_related('source_interface', 'target_interface')
    return {(p.asset_id, p.name) for link in links for p in (link.source_interface, link.target_interface) if p}


def origins(assets):
    """{MAC: porta de origem}. Vence a porta com menos MACs, fora as que ligam roteador e switches."""
    tables = MacTable.objects.filter(asset__in=assets.order_by().values('pk'), read_at__gte=timezone.now() - timedelta(hours=1)).select_related('asset')
    uplinks, found = uplink_ports(), {}
    for table in tables:
        crowd = Counter(table.macs.values())
        for mac, port in table.macs.items():
            if (table.asset_id, port) in uplinks:
                continue
            option = {'device': table.asset, 'port': port, 'others': crowd[port] - 1}
            if mac not in found or (option['others'], table.asset_id) < (found[mac]['others'], found[mac]['device'].pk):
                found[mac] = option
    return found


def origin_of(asset, assets):
    """Porta em que um equipamento cadastrado aparece, pelo MAC do cadastro ou o visto pelo roteador."""
    if asset.kind in ('router', 'switch') or not asset.ip:
        return None
    seen = DiscoveredHost.objects.filter(asset__in=assets.order_by().values('pk'), ip=asset.ip).order_by('-last_seen').first()
    mac = seen.mac if seen else asset.mac.upper().replace('-', ':')
    return origins(assets).get(mac) if mac else None


def macs_of(items, assets):
    """{id do equipamento: MAC}: o visto pelo roteador no IP dele ou, na falta, o do cadastro."""
    seen = {}
    for ip, mac in DiscoveredHost.objects.filter(asset__in=assets.order_by().values('pk'), ip__in=[a.ip for a in items if a.ip]).order_by('last_seen').values_list('ip', 'mac'):
        seen[ip] = mac
    macs = {a.pk: seen.get(a.ip) or a.mac.upper().replace('-', ':') for a in items if a.kind not in ('router', 'switch') and a.ip}
    return {pk: mac for pk, mac in macs.items() if mac}


def places_of(items, assets):
    """{id do equipamento: porta de origem} para uma lista, com uma única leitura das tabelas."""
    found, macs = origins(assets), macs_of(items, assets)
    return {pk: found[mac] for pk, mac in macs.items() if mac in found}


def request_search(assets):
    """Pede leitura imediata; quem tem rota e credenciais é o coletor do servidor."""
    now, count = timezone.now(), 0
    for asset in assets.filter(enabled=True, collection_mode='central', ip__isnull=False):
        if asset.protocol == 'ros_api' or asset.kind == 'switch' and asset.protocol in ('snmp', 'snmpv3'):
            MacTable.objects.update_or_create(asset=asset, defaults={'requested_at': now})
            count += 1
    return count


@login_required
@user_passes_test(access.can_edit)
@never_cache
def discovery(request):
    assets = access.visible_assets(request.user)
    hosts = DiscoveredHost.objects.filter(asset__in=assets.order_by().values('pk'))
    if request.method == 'POST' and 'search' in request.POST:
        if not request_search(assets):
            messages.error(request, 'Nenhum MikroTik ou switch gerenciável é coletado pelo servidor GesTi.')
        return redirect('netcontrol-discovery')
    if request.method == 'POST':
        raw = request.POST.get('host', '')
        host = get_object_or_404(hosts, pk=raw if raw.isascii() and raw.isdigit() else 0)
        host.ignored = not host.ignored
        host.save(update_fields=['ignored'])
        messages.success(request, f'{host.name or host.ip} {"ocultado" if host.ignored else "voltou para a lista"}.')
        return redirect(request.get_full_path())
    known = NetworkAsset.objects.values_list('ip', 'mac')
    ips = {str(ip) for ip, _ in known if ip}
    macs = {mac.upper().replace('-', ':') for _, mac in known if mac}
    kind, search = request.GET.get('kind', ''), request.GET.get('q', '').strip().lower()
    everything, ignored = request.GET.get('all') == '1', request.GET.get('ignored') == '1'
    places = origins(assets)
    kinds, rows, hidden = dict(NetworkAsset.KINDS), [], 0
    for host in hosts.filter(ignored=ignored).select_related('asset').order_by('ip'):
        if host.ip in ips or host.mac in macs:
            continue
        if is_private(host.mac) and not everything:
            hidden += 1
            continue
        maker = vendor(host.mac[:8]) if not is_private(host.mac) else ''
        suggestion = guess(host, maker)
        if kind and suggestion != kind or search and search not in f'{host.name} {host.ip} {host.mac} {maker} {host.interface}'.lower():
            continue
        name = host.name or f'{kinds[suggestion]} {host.ip}'
        query = {'name': name, 'ip': host.ip, 'mac': host.mac, 'kind': suggestion, 'manufacturer': maker,
                 'web_port': 80 if suggestion in PAGE else '', 'service_ports': PORTS.get(suggestion, '')}
        rows.append({'host': host, 'place': places.get(host.mac), 'vendor': maker, 'kind': kinds[suggestion], 'sort': (suggestion == 'other', suggestion, tuple(map(int, host.ip.split('.'))) if '.' in host.ip else (999,)),
                     'query': urlencode({k: v for k, v in query.items() if v})})
    rows.sort(key=lambda r: r['sort'])
    return render(request, 'netcontrol/discovery.html', {
        'rows': rows, 'hidden': hidden, 'kinds': NetworkAsset.KINDS, 'kind': kind, 'q': request.GET.get('q', ''), 'everything': everything,
        'ignored': ignored, 'searching': MacTable.objects.filter(asset__in=assets.order_by().values('pk'), requested_at__gte=timezone.now() - SEARCH_LIMIT).exists(),
        'updated': hosts.aggregate(at=Max('last_seen'))['at']})
