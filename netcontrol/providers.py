"""Provedores de internet: o IP fixo de cada link, conferido nos endereços do MikroTik."""
import ipaddress
from datetime import timedelta

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from flow.services import ZONE

from . import access
from .audit import record
from .incidents import close_incident, notify, open_incident
from .models import Interface, NetworkAsset, NetworkIncident, Provider

editor = user_passes_test(access.can_edit)
TONES = {'up': 'good', 'down': 'bad', 'missing': 'warn', 'waiting': ''}
RESPONDING = ('online', 'degraded')


def update(asset, wan, at, now):
    """Chamado a cada coleta do roteador, com os endereços lidos dele."""
    providers = list(asset.providers.select_related('port'))
    if not providers:
        return
    ports = {p.name: p for p in Interface.objects.filter(asset=asset)}
    for provider in providers:
        match = next((a for a in wan if provider.ip == a['ip']), None) or next((a for a in wan if provider.ip == a['remote']), None)
        before = provider.state
        if match and match['up']:
            close_incident(asset, 'provider', at, provider.port)
            provider.state, provider.active, provider.port = 'up', match['active'], ports.get(match['interface'])
        elif before in ('waiting', 'missing') and not match:
            provider.state, provider.active = 'missing', False
        else:
            provider.port = provider.port or ports.get(match['interface'] if match else '')
            provider.state, provider.active = 'down', False
            detail = f'{provider.name} ({provider.ip}) sem conexão no {asset.name}' + (f', interface {provider.port.name}' if provider.port else '') + '.'
            incident = open_incident(asset, 'provider', at, detail, provider.port)
            # A reconnection takes seconds; the message waits for the next reading.
            if at > incident.opened_at:
                since = f'{incident.opened_at.astimezone(ZONE):%d/%m/%Y %H:%M}'
                support = f' Suporte: {provider.support}.' if provider.support else ''
                notify(asset, 'provider', at, now, f'{incident.detail} Desde {since} (Brasília).{support}', provider.port)
        if provider.state != before:
            provider.changed_at = at
        provider.save(update_fields=['state', 'active', 'port', 'changed_at'])


def describe(provider, asset, now):
    fresh = asset.live_status(now) in RESPONDING and 'wan' in asset.snapshot
    state = provider.state if fresh else 'waiting'
    since = f'{provider.changed_at.astimezone(ZONE):%d/%m %H:%M}' if provider.changed_at else ''
    note = {'up': f'Conectado desde {since}' if since else '', 'down': f'Fora desde {since}',
            'missing': 'Este IP não está em nenhuma interface do MikroTik. Confira o número.',
            'waiting': 'Será conferido na próxima coleta do MikroTik.' if asset.live_status(now) in RESPONDING else 'O MikroTik está sem coleta recente; o estado do link é desconhecido.'}[state]
    port = provider.port
    return {'id': provider.pk, 'name': provider.name, 'ip': provider.ip, 'router': asset.name, 'support': provider.support,
            'port': port.name if port else '', 'state': state, 'label': dict(Provider.STATES)[state], 'tone': TONES[state], 'note': note,
            'active': state == 'up' and provider.active, 'rx_bps': port.rx_bps if port and state == 'up' else None,
            'tx_bps': port.tx_bps if port and state == 'up' else None}


def rows(assets, now=None):
    now = now or timezone.now()
    known = {a.pk: a for a in assets}
    found = [describe(p, known[p.router_id], now) for p in Provider.objects.filter(router__in=list(known)).select_related('port')]
    return sorted(found, key=lambda r: ({'down': 0, 'missing': 1, 'waiting': 2, 'up': 3}[r['state']], r['name'].lower()))


def outages(provider, now):
    """Quedas dos últimos 30 dias. Só existem depois que o IP foi visto em uma interface."""
    start = now - timedelta(days=30)
    if not provider.port_id:
        return {'items': [], 'count': 0, 'seconds': 0}
    items = [i for i in NetworkIncident.objects.filter(kind='provider', interface=provider.port_id) if (i.resolved_at or now) >= start]
    seconds = sum(((i.resolved_at or now) - max(i.opened_at, start)).total_seconds() for i in items)
    return {'items': items[:10], 'count': len(items), 'seconds': int(max(0, seconds))}


def visible(user):
    return Provider.objects.filter(router__in=access.visible_assets(user).order_by().values('pk')).select_related('router', 'port')


def routers(user):
    return access.visible_assets(user).filter(kind='router', protocol='ros_api').order_by('name')


def suggestions(user):
    """Endereços de internet que o MikroTik já mostrou, para escolher em vez de digitar."""
    used = set(visible(user).values_list('ip', flat=True))
    found = {}
    for router in routers(user):
        for item in router.snapshot.get('wan') or []:
            try:
                public = ipaddress.IPv4Address(item['ip']).is_global
            except ValueError:
                continue
            if (public or item['active']) and item['ip'] not in used:
                found[item['ip']] = item['interface']
    return found


class ProviderForm(forms.ModelForm):
    class Meta:
        model = Provider
        fields = ('name', 'ip', 'router', 'support')
        labels = {'name': 'Nome do provedor', 'ip': 'IP fixo do provedor', 'router': 'MikroTik em que o link chega', 'support': 'Suporte do provedor (opcional)'}
        help_texts = {'ip': 'O IP que o provedor entregou e que aparece no MikroTik.', 'support': 'Telefone ou código do cliente. Aparece no aviso de queda.'}
        widgets = {'name': forms.TextInput(attrs={'placeholder': 'Ex.: DTEL 500M'}),
                   'ip': forms.TextInput(attrs={'placeholder': 'Ex.: 203.0.113.10', 'list': 'wan-ips', 'autocomplete': 'off'}),
                   'support': forms.TextInput(attrs={'placeholder': 'Ex.: 0800 000 0000, contrato 1234'})}

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        field = self.fields['router']
        field.queryset = routers(user)
        field.empty_label = 'Escolha o MikroTik'
        if field.queryset.count() == 1 and not self.instance.pk:
            field.initial = field.queryset.first()


def summary(provider):
    return {'nome': provider.name, 'ip': provider.ip, 'roteador': str(provider.router), 'suporte': provider.support}


@login_required
@editor
@never_cache
def provider_list(request):
    now = timezone.now()
    items = [{**describe(p, p.router, now), 'port_row': p.port, 'outages': outages(p, now)} for p in visible(request.user)]
    return render(request, 'netcontrol/providers.html', {'items': items, 'has_router': routers(request.user).exists()})


@login_required
@editor
@never_cache
def provider_form(request, pk=None):
    provider = get_object_or_404(visible(request.user), pk=pk) if pk else None
    before = summary(provider) if provider else {}
    where = (provider.ip, provider.router_id) if provider else None
    form = ProviderForm(request.POST or None, instance=provider, user=request.user)
    if request.method == 'POST' and form.is_valid():
        saved = form.save(commit=False)
        if where and where != (saved.ip, saved.router_id):
            # Another address is another link: the old state says nothing about it.
            close_incident(NetworkAsset.objects.get(pk=where[1]), 'provider', timezone.now(), saved.port)
            saved.state, saved.port, saved.active, saved.changed_at = 'waiting', None, False, None
        saved.save()
        after = summary(saved)
        changes = {k: {'before': before.get(k), 'after': v} for k, v in after.items() if before.get(k) != v}
        if changes:
            record('update' if provider else 'create', saved, changes, request.user.get_username())
        messages.success(request, f'Provedor “{saved.name}” salvo. O estado aparece na próxima coleta do MikroTik.')
        return redirect('netcontrol-providers')
    return render(request, 'netcontrol/provider_form.html', {'form': form, 'provider': provider, 'found': suggestions(request.user)},
                  status=400 if form.errors else 200)


@login_required
@editor
@require_POST
def provider_delete(request, pk):
    provider = get_object_or_404(visible(request.user), pk=pk)
    close_incident(provider.router, 'provider', timezone.now(), provider.port)
    record('delete', provider, summary(provider), request.user.get_username())
    provider.delete()
    messages.success(request, 'Provedor removido. Nada foi alterado no MikroTik.')
    return redirect('netcontrol-providers')
