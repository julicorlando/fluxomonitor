"""Conexões físicas entre equipamentos: cadastro, estado ao vivo e mapa."""
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from . import access
from .audit import record
from .models import Interface, NetworkLink

editor = user_passes_test(access.can_edit)
SIDES = ('source', 'target')
STATES = {'up': 'Ativa', 'down': 'Sem link', 'offline': 'Equipamento offline', 'closed': 'Fora do horário', 'stale': 'Sem dados recentes', 'unknown': 'Informe as portas'}
ORDER = ['offline', 'down', 'stale', 'unknown', 'closed', 'up']
RESPONDING = ('online', 'degraded')


def visible_links(assets):
    """As duas pontas precisam estar no escopo do usuário."""
    ids = assets.order_by().values('pk')
    return NetworkLink.objects.filter(source__in=ids, target__in=ids).select_related(
        'source__company', 'target__company', 'source_interface', 'target_interface')


def describe(link, now):
    ports = [link.source_interface, link.target_interface]
    status = [link.source.live_status(now), link.target.live_status(now)]
    # A port reading only counts while its own device is being read.
    fresh = [p for p, s in zip(ports, status) if p and s in RESPONDING]
    if 'offline' in status:
        state = 'offline'
    elif 'closed' in status:
        state = 'closed'
    elif any(p.status == 'offline' for p in fresh):
        state = 'down'
    elif any(p.status == 'online' for p in fresh):
        state = 'up'
    else:
        state = 'stale' if any(ports) else 'unknown'
    speeds = [p.speed_bps for p in fresh if p.status == 'online' and p.speed_bps]
    speed = min(speeds) if state == 'up' and speeds else None
    rx = tx = None
    if state == 'up':
        # Always from the first device's point of view.
        near, far = ports
        if near in fresh and near.rx_bps is not None:
            rx, tx = near.rx_bps, near.tx_bps
        elif far in fresh and far.rx_bps is not None:
            rx, tx = far.tx_bps, far.rx_bps
    peak = max((v for v in (rx, tx) if v is not None), default=None)
    return {'link': link, 'state': state, 'label': STATES[state], 'speed': speed, 'rx': rx, 'tx': tx,
            'usage': min(100, round(100 * peak / speed)) if speed and peak is not None else None,
            'mismatch': state == 'up' and len(set(speeds)) > 1,
            'source_port': ports[0].name if ports[0] else '', 'target_port': ports[1].name if ports[1] else ''}


def link_rows(assets, now=None):
    now = now or timezone.now()
    rows = [describe(link, now) for link in visible_links(assets)]
    return sorted(rows, key=lambda r: (ORDER.index(r['state']), r['link'].source.name.lower(), r['link'].target.name.lower(), r['link'].pk))


def neighbours(asset, assets):
    """{id da porta: equipamento na outra ponta} para a página do equipamento."""
    found = {}
    for link in visible_links(assets).filter(Q(source=asset) | Q(target=asset)).order_by('-automatic', '-evidence', 'pk'):
        if link.source_id == asset.pk and link.source_interface_id:
            found[link.source_interface_id] = link.target
        if link.target_id == asset.pk and link.target_interface_id:
            found[link.target_interface_id] = link.source
    return found


class LinkForm(forms.ModelForm):
    class Meta:
        model = NetworkLink
        fields = ('source', 'source_interface', 'target', 'target_interface', 'evidence', 'notes')
        labels = {'source': 'Equipamento', 'source_interface': 'Porta', 'target': 'Equipamento', 'target_interface': 'Porta',
                  'evidence': 'Origem da informação', 'notes': 'Observação'}
        widgets = {'notes': forms.TextInput(attrs={'placeholder': 'Ex.: cabo azul, patch panel 12'})}

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        assets = access.visible_assets(user).order_by('name')
        # Keeps a virtual port that an older record already uses.
        current = [getattr(self.instance, f'{side}_interface_id') for side in SIDES]
        ports = Interface.objects.filter(asset__in=assets.order_by().values('pk')).filter(Q(physical=True) | Q(pk__in=[c for c in current if c]))
        for side in SIDES:
            self.fields[side].queryset = assets
            self.fields[side].empty_label = 'Escolha o equipamento'
            self.fields[side].label_from_instance = lambda a: f'{a.name} · {a.ip}' if a.ip and a.ip not in a.name else a.name
            field = self.fields[f'{side}_interface']
            field.queryset = ports.select_related('asset').order_by('asset__name', 'index')
            field.empty_label = 'Não sei / não informar'
        self.ports = ports
        # Detected links belong to the system; saving one here turns it into a manual record.
        self.fields['evidence'].choices = [c for c in NetworkLink.EVIDENCE if c[0] != 'detected']
        if self.instance.automatic:
            self.initial['evidence'] = 'manual'

    def port_options(self):
        """Portas por equipamento, com a conexão que já ocupa cada uma."""
        used = {}
        for link in NetworkLink.objects.exclude(pk=self.instance.pk).exclude(automatic=True).values_list('source_interface_id', 'target_interface_id'):
            used.update({pk: True for pk in link if pk})
        result = {}
        for port in self.ports.order_by('index'):
            state = {'online': 'com link', 'offline': 'sem link'}.get(port.status, '')
            text = ' · '.join(filter(None, [port.name, state, 'em uso' if port.pk in used else '']))
            result.setdefault(str(port.asset_id), []).append({'id': port.pk, 'text': text, 'used': port.pk in used})
        return result

    def clean(self):
        data = super().clean()
        source, target = data.get('source'), data.get('target')
        if source and target and source == target:
            self.add_error('target', 'Escolha um equipamento diferente do primeiro.')
        for side in SIDES:
            port = data.get(f'{side}_interface')
            if port and data.get(side) and port.asset_id != data[side].pk:
                self.add_error(f'{side}_interface', 'Esta porta não é do equipamento escolhido.')
        if self.errors:
            return data
        others = NetworkLink.objects.exclude(pk=self.instance.pk).exclude(automatic=True)
        for side in SIDES:
            port = data.get(f'{side}_interface')
            if port and others.filter(Q(source_interface=port) | Q(target_interface=port)).exists():
                self.add_error(f'{side}_interface', 'Esta porta já está em outra conexão.')
        if self.errors:
            return data
        ends = {source.pk: data.get('source_interface'), target.pk: data.get('target_interface')}
        pair = others.filter(Q(source=source, target=target) | Q(source=target, target=source))
        for other in pair:
            known = {other.source_id: other.source_interface_id, other.target_id: other.target_interface_id}
            # Two cables between the same devices are valid when the ports tell them apart.
            if not any(ends[pk] and known[pk] and ends[pk].pk != known[pk] for pk in ends):
                raise forms.ValidationError('Já existe uma conexão entre estes equipamentos. Edite a existente ou informe portas diferentes nas duas.')
        return data


def snapshot(link):
    return {'origem': str(link.source), 'porta_origem': link.source_interface.name if link.source_interface else '',
            'destino': str(link.target), 'porta_destino': link.target_interface.name if link.target_interface else '',
            'evidencia': link.evidence, 'observacao': link.notes}


@login_required
@editor
@never_cache
def link_list(request):
    assets = access.visible_assets(request.user)
    company = request.GET.get('company', '')
    if company:
        assets = assets.filter(company__code=company)
    rows = link_rows(assets)
    # Links to another company also count, even when the filter hides them.
    linked = {pk for pair in visible_links(access.visible_assets(request.user)).values_list('source_id', 'target_id') for pk in pair}
    return render(request, 'netcontrol/links.html', {
        'rows': rows, 'loose': assets.exclude(pk__in=linked).order_by('name'), 'companies': access.companies(request.user), 'company': company,
        'can_connect': assets.count() > 1, 'active': sum(r['state'] == 'up' for r in rows),
        'problems': sum(r['state'] in ('offline', 'down', 'stale') for r in rows),
        'incomplete': sum(not (r['source_port'] and r['target_port']) for r in rows)})


@login_required
@editor
@never_cache
def link_form(request, pk=None):
    link = get_object_or_404(visible_links(access.visible_assets(request.user)), pk=pk) if pk else None
    before = snapshot(link) if link else {}
    raw = request.GET.get('device', '')
    form = LinkForm(request.POST or None, instance=link, user=request.user, initial={} if link else {'target': raw if raw.isascii() and raw.isdigit() else None})
    if request.method == 'POST' and form.is_valid():
        form.instance.automatic = False
        saved = form.save()
        NetworkLink.objects.filter(automatic=True, target__in=[saved.source_id, saved.target_id]).delete()
        after = snapshot(saved)
        changes = {k: {'before': before.get(k), 'after': v} for k, v in after.items() if before.get(k) != v}
        if changes:
            record('update' if link else 'create', saved, changes, request.user.get_username())
        messages.success(request, f'Conexão entre “{saved.source}” e “{saved.target}” salva.')
        return redirect('netcontrol-link-create' if 'another' in request.POST else 'netcontrol-links')
    return render(request, 'netcontrol/link_form.html', {'form': form, 'link': link, 'ports': form.port_options()},
                  status=400 if form.errors else 200)


@login_required
@editor
@require_POST
def link_delete(request, pk):
    link = get_object_or_404(visible_links(access.visible_assets(request.user)), pk=pk)
    record('delete', link, snapshot(link), request.user.get_username())
    if link.automatic:
        # Otherwise the next reading would bring it back.
        link.target.auto_link = False
        link.target.save(update_fields=['auto_link'])
        messages.success(request, f'Conexão removida. A detecção automática da porta de “{link.target.name}” foi desligada; para voltar, edite o equipamento.')
    else:
        messages.success(request, 'Conexão removida. Os equipamentos não foram alterados.')
    link.delete()
    return redirect('netcontrol-links')
