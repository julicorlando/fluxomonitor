"""Relatório de TI para o síndico: período escolhido, linguagem simples, PDF para entregar."""
import re
from collections import defaultdict
from datetime import date, timedelta

from django import forms
from django.contrib.auth.decorators import login_required, user_passes_test
from django.db.models import Count, Min
from django.http import HttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache

from flow.services import ZONE
from helpdesk.services import company_ids
from helpdesk.models import Company, Ticket

from . import access, printers
from .availability import day_bounds, percent
from .models import HourlyStat, NetworkIncident, Provider
from .reports import MAX_DAYS, build, clip, duration
from .schedule import relevant

GROUPS = {'router': 'Roteadores', 'switch': 'Switches (distribuição da rede)', 'ap': 'Pontos de Wi-Fi', 'camera': 'Câmeras', 'nvr': 'Gravadores de vídeo',
          'printer': 'Impressoras', 'server': 'Servidores', 'other': 'Outros equipamentos'}
SOON = 20  # Percentual em que a compra deve ser programada.
PARTS = [('imaging unit', 'Unidade de imagem'), ('drum', 'Cilindro'), ('waste', 'Recipiente de resíduos'), ('fuser', 'Fusor'), ('transfer', 'Rolo de transferência'),
         ('belt', 'Correia'), ('toner', 'Toner'), ('ink', 'Tinta')]
TONES = {'cyan': 'ciano', 'magenta': 'magenta', 'yellow': 'amarelo', 'black': 'preto'}


def supply_name(item):
    """“Magenta Imaging Unit, Phaser 7500, P/N 108R00861” vira “Unidade de imagem magenta (código 108R00861)”."""
    text = item['name']
    part = next((label for word, label in PARTS if word in text.lower()), None)
    if not part:
        return text
    code = re.search(r'P/N\s*:?\s*([A-Z0-9-]{5,})', text)
    return ' '.join(filter(None, [part, TONES.get(printers.tone(item)), f'(código {code[1]})' if code else '']))


def printed(asset, begin, limit):
    """Páginas no período pela diferença do contador; None quando não há leituras."""
    samples = asset.samples.filter(data__printer__pages__gte=0, collected_at__lt=limit)
    last = samples.filter(collected_at__gte=begin).order_by('-collected_at').first()
    first = samples.filter(collected_at__lt=begin).order_by('-collected_at').first() or samples.order_by('collected_at').first()
    if not last or not first:
        return None
    pages = last.data['printer']['pages'] - first.data['printer']['pages']
    return pages if pages >= 0 else None


def incidents_of(assets, start, end, now):
    """Paradas do período que um administrador pode classificar como falso alerta."""
    begin, finish = day_bounds(start, end)
    limit = min(finish, now)
    items = NetworkIncident.objects.filter(asset__in=[a.pk for a in assets], kind__in=('offline', 'provider'), opened_at__lt=limit).exclude(
        resolved_at__lte=begin).select_related('asset', 'interface').order_by('-opened_at', '-pk')
    names = {p.port_id: p.name for p in Provider.objects.filter(router__in=[a.pk for a in assets], port__isnull=False)}
    result = []
    for item in relevant(items, now):
        item.clipped = clip(item, begin, limit)
        item.duration = duration(item.clipped)
        item.title = f'Internet {names.get(item.interface_id, "do provedor")}' if item.kind == 'provider' else item.asset.name
        result.append(item)
    return result


def gather(user, assets, start, end, ignored=(), company=None, tickets=True, now=None):
    now = now or timezone.now()
    assets = list(assets)
    begin, finish = day_bounds(start, end)
    limit = min(finish, now)
    everything = incidents_of(assets, start, end, now)
    skipped = [i for i in everything if i.pk in ignored]
    events = [i for i in everything if i.pk not in ignored]
    excused, falls = defaultdict(float), defaultdict(list)
    for item in skipped:
        if item.kind == 'offline':
            excused[item.asset_id] += item.clipped
    for item in events:
        if item.kind == 'offline':
            falls[item.asset_id].append(item)
    groups, machines = {}, []
    for row in build(assets, start, end, now)['rows']:
        asset = row['asset']
        # A false alarm leaves the account entirely: it is neither up nor down.
        down = max(0, row['down'] - excused[asset.pk])
        machine = {'name': asset.name, 'kind': asset.kind, 'up': row['up'], 'down': down, 'availability': percent(row['up'], down), 'falls': len(falls[asset.pk]), 'goal': asset.sla_target}
        machines.append(machine)
        group = groups.setdefault(asset.kind, {'label': GROUPS.get(asset.kind, 'Outros equipamentos'), 'count': 0, 'up': 0, 'down': 0, 'falls': 0})
        group['count'] += 1
        for key in ('up', 'down', 'falls'):
            group[key] += machine[key]
    groups = [{**groups[k], 'availability': percent(groups[k]['up'], groups[k]['down']), 'downtime': duration(groups[k]['down'])} for k in GROUPS if k in groups]
    providers = []
    for provider in Provider.objects.filter(router__in=[a.pk for a in assets]).select_related('port'):
        cuts = [i for i in events if i.kind == 'provider' and provider.port_id and i.interface_id == provider.port_id]
        providers.append({'name': provider.name, 'falls': len(cuts), 'seconds': sum(i.clipped for i in cuts), 'downtime': duration(sum(i.clipped for i in cuts)),
                          'state': {'up': 'Conectado', 'down': 'Fora'}.get(provider.state, 'Sem leitura')})
    machines_print, buy = [], []
    for asset in assets:
        if asset.kind != 'printer' or not asset.snapshot.get('printer'):
            continue
        data = printers.describe(asset.snapshot['printer'])
        low = sorted((s for s in data['supplies'] if s['percent'] is not None and s['percent'] <= SOON), key=lambda s: s['percent'])
        machines_print.append({'name': asset.name, 'pages': printed(asset, begin, limit), 'total': data['pages'],
                               'supplies': ', '.join(f'{supply_name(s)}: {s["percent"]:.0f}%' for s in low) or 'Sem compra prevista'})
        buy += [(s['percent'], asset.name, supply_name(s)) for s in low]
    support = None
    if tickets:
        allowed = Ticket.objects.filter(company_id__in=company_ids(user))
        if company:
            allowed = allowed.filter(company=company)
        opened = allowed.filter(created_at__gte=begin, created_at__lt=limit)
        labels = dict(Ticket.CATEGORIES)
        support = {'opened': opened.count(), 'resolved': allowed.filter(resolved_at__gte=begin, resolved_at__lt=limit).count(),
                   'pending': allowed.filter(status__in=('open', 'working', 'waiting')).count(),
                   'categories': [(labels.get(r['category'], r['category']), r['n']) for r in opened.values('category').annotate(n=Count('id')).order_by('-n', 'category')]}
    up, down = sum(m['up'] for m in machines), sum(m['down'] for m in machines)
    first = HourlyStat.objects.filter(asset__in=[a.pk for a in assets]).aggregate(at=Min('hour'))['at']
    data = {'scheduled': any(a.has_schedule for a in assets), 'start': start, 'end': end, 'limit': limit, 'groups': groups, 'providers': providers, 'printers': machines_print, 'support': support, 'events': events, 'skipped': len(skipped),
            'availability': percent(up, down), 'downtime': duration(down), 'falls': sum(m['falls'] for m in machines), 'count': len(machines),
            'since': first if first and first >= begin + timedelta(days=1) else None, 'pages': sum(p['pages'] or 0 for p in machines_print) if any(p['pages'] is not None for p in machines_print) else None}
    data['attention'] = attention(machines, providers, buy, events)
    data['summary'] = summary(data)
    return data


def attention(machines, providers, buy, events):
    items = [('Comprar agora' if level <= printers.LOW_PERCENT else 'Programar compra', f'{part} da {name}: restam {level:.0f}%.') for level, name, part in sorted(buy)]
    items += [('Internet', f'{p["name"]} ficou fora {p["falls"]} {"vez" if p["falls"] == 1 else "vezes"}, somando {p["downtime"]}.') for p in providers if p['falls']]
    pending = [i for i in events if not i.resolved_at]
    items += [('Em aberto', f'{i.title} está fora desde {i.opened_at.astimezone(ZONE):%d/%m/%Y %H:%M}.') for i in pending]
    below = sorted((m for m in machines if m['availability'] is not None and m['falls'] and m['availability'] < m['goal']), key=lambda m: m['availability'])
    items += [('Acompanhar', f'{m["name"]} ficou {duration(m["down"])} fora do ar em {m["falls"]} {"queda" if m["falls"] == 1 else "quedas"}.') for m in below]
    return items[:12]


def number(value):
    return f'{value:,}'.replace(',', '.')


def ratio(value):
    return '—' if value is None else f'{value:.2f}'.rstrip('0').rstrip('.').replace('.', ',') + '%'


def summary(d):
    lines = []
    if d['availability'] is None:
        lines.append('Ainda não há medições suficientes neste período para calcular o funcionamento da rede.')
    else:
        lines.append(f'Os {d["count"]} equipamentos acompanhados funcionaram em {ratio(d["availability"])} do tempo medido' +
                     (f', com {d["falls"]} {"parada registrada" if d["falls"] == 1 else "paradas registradas"}.' if d['falls'] else ', sem nenhuma parada registrada.'))
    if d['providers']:
        cuts = sum(p['falls'] for p in d['providers'])
        lines.append(f'A internet conta com {len(d["providers"])} {"provedor" if len(d["providers"]) == 1 else "provedores"}, ' +
                     ('sem quedas registradas.' if not cuts else f'com {cuts} {"queda registrada" if cuts == 1 else "quedas registradas"} no período.'))
    if d['pages'] is not None:
        lines.append(f'As impressoras monitoradas produziram {number(d["pages"])} páginas.')
    if d['support']:
        s = d['support']
        pending = f'{number(s["pending"])} {"continua" if s["pending"] == 1 else "continuam"} em andamento hoje' if s['pending'] else 'nenhum está em andamento hoje'
        if s['opened'] or s['resolved'] or s['pending']:
            lines.append(f'O suporte de TI recebeu {number(s["opened"])} {"chamado" if s["opened"] == 1 else "chamados"} e resolveu {number(s["resolved"])}; {pending}.')
        else:
            lines.append('O suporte de TI não recebeu chamados no período.')
    return lines


class StewardForm(forms.Form):
    start = forms.DateField(label='De', widget=forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'))
    end = forms.DateField(label='Até', widget=forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'))
    company = forms.ModelChoiceField(label='Empresa', queryset=Company.objects.none(), required=False, empty_label='Todas')
    recipient = forms.CharField(label='Nome do síndico', max_length=80, required=False)
    author = forms.CharField(label='Responsável pelo relatório', max_length=80, required=False)
    role = forms.CharField(label='Cargo', max_length=80, required=False, initial='Tecnologia da Informação')
    tickets = forms.BooleanField(label='Incluir resumo dos chamados de suporte', required=False)
    done = forms.CharField(label='Serviços realizados no período', max_length=2500, required=False, widget=forms.Textarea(attrs={'rows': 5}), help_text='Um por linha.')
    requests = forms.CharField(label='Solicitações e investimentos para aprovação', max_length=2500, required=False, widget=forms.Textarea(attrs={'rows': 5}), help_text='Um por linha.')

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['company'].queryset = access.companies(user)

    def clean(self):
        data = super().clean()
        start, end = data.get('start'), data.get('end')
        if start and end and (end < start or (end - start).days >= MAX_DAYS or end > timezone.localdate()):
            raise forms.ValidationError(f'Período inválido. Use até {MAX_DAYS} dias, sem datas futuras.')
        return data


def periods(today):
    first = today.replace(day=1)
    last = first - timedelta(days=1)
    return [('Este mês', first, today), ('Mês passado', last.replace(day=1), last), ('Últimos 30 dias', today - timedelta(days=29), today)]


@login_required
@user_passes_test(access.can_edit)
@never_cache
def steward_page(request):
    today = timezone.localdate()
    defaults = {'start': today.replace(day=1), 'end': today, 'author': request.user.get_full_name() or request.user.get_username(), 'tickets': True, 'role': 'Tecnologia da Informação'}
    chosen = {k: request.GET[k] for k in ('start', 'end', 'company') if request.GET.get(k)}
    form = StewardForm(request.POST or None, user=request.user, initial={**defaults, **chosen})
    assets = access.visible_assets(request.user)
    period = (defaults['start'], defaults['end'])
    if request.method == 'POST':
        if form.is_valid():
            values = form.cleaned_data
            period = (values['start'], values['end'])
            if values['company']:
                assets = assets.filter(company=values['company'])
            if 'pdf' in request.POST:
                ignored = {int(v) for v in request.POST.getlist('ignore') if v.isascii() and v.isdigit() and len(v) < 18}
                from .steward_pdf import render_pdf
                data = gather(request.user, assets, *period, ignored, values['company'], values['tickets'])
                content = render_pdf(data, values, timezone.localtime())
                response = HttpResponse(content, content_type='application/pdf')
                response['Content-Disposition'] = f'attachment; filename="relatorio-ti-sindico-{period[0]:%Y%m%d}-{period[1]:%Y%m%d}.pdf"'
                response['Cache-Control'] = 'private, no-store'
                return response
    elif chosen:
        try:
            wanted = date.fromisoformat(chosen.get('start', str(period[0]))), date.fromisoformat(chosen.get('end', str(period[1])))
            if wanted[0] <= wanted[1] <= today and (wanted[1] - wanted[0]).days < MAX_DAYS:
                period = wanted
        except ValueError:
            pass
    return render(request, 'netcontrol/steward.html', {
        'form': form, 'periods': periods(today), 'period': period, 'events': incidents_of(list(assets), *period, timezone.now()),
        'marked': set(request.POST.getlist('ignore'))}, status=400 if form.errors else 200)
