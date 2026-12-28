"""Aparelhos vistos pelo roteador e ainda sem cadastro no monitoramento."""
import re
from functools import lru_cache
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.db.models import Max
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache

from . import access
from .models import DiscoveredHost, NetworkAsset

# First match wins; checked against name, platform and manufacturer.
RULES = [('nvr', r'\bnvr|\bdvr|\bmhdx|\bnvd\b'),
         ('printer', r'print|impressora|xerox|phaser|brother|epson|lexmark|kyocera|ricoh|konica|zebra tech|\bbrn[0-9a-f]|\bnpi[0-9a-f]'),
         ('camera', r'camera|câmera|ipcam|\bvip[- ]?\d|hikvision|dahua|axis comm|vivotek|reolink'),
         ('ap', r'ubiquiti|unifi|\buap|access ?point|ruckus|\bap[- _]?\d|aruba|cambium'),
         ('router', r'mikrotik|routerboard'),
         ('switch', r'switch|\bsw[- _]?\d|\bsg[- ]?\d{4}'),
         ('server', r'server|servidor|\bsrv|vmware|proxmox|synology|qnap|supermicro')]
PORTS = {'camera': '554', 'nvr': '554'}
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


@login_required
@user_passes_test(access.can_edit)
@never_cache
def discovery(request):
    hosts = DiscoveredHost.objects.filter(asset__in=access.visible_assets(request.user).order_by().values('pk'))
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
        rows.append({'host': host, 'vendor': maker, 'kind': kinds[suggestion], 'sort': (suggestion == 'other', suggestion, tuple(map(int, host.ip.split('.'))) if '.' in host.ip else (999,)),
                     'query': urlencode({k: v for k, v in query.items() if v})})
    rows.sort(key=lambda r: r['sort'])
    return render(request, 'netcontrol/discovery.html', {
        'rows': rows, 'hidden': hidden, 'kinds': NetworkAsset.KINDS, 'kind': kind, 'q': request.GET.get('q', ''), 'everything': everything,
        'ignored': ignored, 'updated': hosts.aggregate(at=Max('last_seen'))['at']})
