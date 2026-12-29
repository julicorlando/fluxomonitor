import hashlib
import secrets

from django.contrib import messages
from django.contrib.staticfiles import finders
from django.contrib.staticfiles.storage import staticfiles_storage
from django.contrib.auth.decorators import login_required, user_passes_test
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_POST

from flow.models import ApiKey

from . import access, printers, schedule
from .attention import issues
from .audit import record
from .availability import rebuild_all
from .discovery import origin_of, places_of
from .forms import AgentForm, NetworkAssetForm
from .links import link_rows, neighbours
from .models import CollectorAgent
from .status import STATUS_LABELS

editor = user_passes_test(access.can_edit)
administrator = user_passes_test(lambda u: u.is_active and u.is_superuser)


@login_required
def dashboard(request):
    assets = access.visible_assets(request.user)
    return render(request, 'netcontrol/dashboard.html', {
        'companies': access.companies(request.user), 'has_assets': assets.exists(), 'can_edit': access.can_edit(request.user),
        'unassigned': assets.filter(company__isnull=True).count() if request.user.is_superuser else 0})


@login_required
@never_cache
def topology_json(request):
    assets = access.visible_assets(request.user)
    if request.GET.get('company'):
        assets = assets.filter(company__code=request.GET['company'])
    now = timezone.now()
    nodes = [{'id': a.pk, 'name': a.name, 'kind': a.kind, 'ip': a.ip, 'last_status': a.live_status(now),
              'location': a.location, 'site_id': a.site_id} for a in assets]
    links = [{'id': r['link'].pk, 'source_id': r['link'].source_id, 'target_id': r['link'].target_id, 'evidence': r['link'].evidence,
              'source_interface__name': r['source_port'], 'target_interface__name': r['target_port'], 'state': r['state'],
              'state_label': r['label'], 'speed_bps': r['speed']} for r in link_rows(assets, now)]
    return JsonResponse({'nodes': nodes, 'links': links})


@login_required
@editor
def devices(request):
    items = access.visible_assets(request.user).order_by('company__code', 'name')
    company = request.GET.get('company', '')
    if company:
        items = items.filter(company__code=company)
    now, items = timezone.now(), list(items)
    places = places_of(items, access.visible_assets(request.user))
    rows = [{'asset': a, 'place': places.get(a.pk), 'status': a.live_status(now), 'label': STATUS_LABELS.get(a.live_status(now), a.last_status)} for a in items]
    return render(request, 'netcontrol/devices.html', {'rows': rows, 'companies': access.companies(request.user), 'company': company})


@sensitive_post_parameters('password', 'community', 'auth_key', 'priv_key')
@login_required
@editor
@never_cache
def device_form(request, pk=None):
    asset = get_object_or_404(access.visible_assets(request.user), pk=pk) if pk else None
    form = NetworkAssetForm(request.POST or None, instance=asset, user=request.user, initial={} if asset else suggested(request.GET))
    if request.method == 'POST' and form.is_valid():
        existed = form.instance.pk
        asset = form.save()
        if existed and set(form.changed_data) & set(schedule.FIELDS):
            rebuild_all(asset.pk)
        messages.success(request, f'Equipamento “{asset.name}” salvo.')
        return redirect('netcontrol-device', asset.pk)
    groups = [
        ('Identificação', 'Como o equipamento aparece no painel e nos relatórios.',
         ('name', 'kind', 'company', 'location', 'criticality', 'site', 'manufacturer', 'model', 'patrimony', 'mac')),
        ('Rede e coleta', 'As consultas são somente leitura.',
         ('ip', 'collection_mode', 'protocol', 'port', 'web_port', 'web_https', 'service_ports', 'expected_interval', 'latency_alert_ms', 'sla_target', 'enabled', 'auto_link')),
        ('Horário de funcionamento', 'Fora do horário, o equipamento desligado não conta como parada nem gera aviso. Deixe tudo vazio para cobrar 24 horas.', schedule.FIELDS),
        ('Credencial de leitura', 'Guardada de forma cifrada. Depois de salva, não é exibida novamente.',
         ('username', 'verify_tls', 'snmp_auth', 'snmp_priv', 'password', 'community', 'auth_key', 'priv_key', 'credential_env', 'clear_secret')),
    ]
    sections = [{'title': title, 'help': text, 'credential': 'password' in names, 'fields': [form[n] for n in names if n in form.fields
                 and not (n == 'clear_secret' and not (asset and asset.has_secret))]} for title, text, names in groups]
    return render(request, 'netcontrol/device_form.html', {'form': form, 'sections': sections, 'asset': asset},
                  status=400 if form.errors else 200)


def suggested(query):
    """Valores vindos da tela de descoberta; o formulário ainda valida tudo."""
    values = {k: query[k][:120] for k in ('name', 'ip', 'mac', 'kind', 'manufacturer', 'web_port', 'service_ports') if query.get(k)}
    return {**values, 'protocol': 'http_icmp', 'collection_mode': 'central'} if values else {}


@login_required
@administrator
@require_POST
@never_cache
def host_token(request, pk):
    """Gera (ou troca) o token do agente instalado em um servidor."""
    asset = get_object_or_404(access.visible_assets(request.user), pk=pk, kind='server')
    token = secrets.token_urlsafe(32)
    digest = hashlib.sha256(token.encode()).hexdigest()
    with transaction.atomic():
        agent = CollectorAgent.objects.select_related('api_key').filter(device=asset).first()
        if agent:
            ApiKey.objects.filter(pk=agent.api_key_id).update(digest=digest, enabled=True)
        else:
            key = ApiKey.objects.create(name=f'servidor {asset.pk}: {asset.name}'[:100], can_read=False, can_ingest=False, digest=digest)
            agent = CollectorAgent.objects.create(name=f'Servidor {asset.pk}: {asset.name}'[:100], api_key=key, can_ingest=False, device=asset)
        record('netcontrol_host_token', agent, {'equipamento': asset.name}, request.user.get_username())
    return render(request, 'netcontrol/host_token.html', {'asset': asset, 'token': token, 'base': f'{request.scheme}://{request.get_host()}'})


@login_required
def app_page(request):
    return render(request, 'netcontrol/app.html', {'available': bool(finders.find('netcontrol/app/gesti-rede.apk')) or staticfiles_storage.exists('netcontrol/app/gesti-rede.apk')})


def legacy_create(request):
    return redirect('netcontrol-asset-create')


@login_required
@never_cache
def device_detail(request, pk):
    asset = get_object_or_404(access.visible_assets(request.user), pk=pk)
    status = asset.live_status()
    ports, peers = list(asset.interfaces.order_by('-physical', 'index')), neighbours(asset, access.visible_assets(request.user))
    for port in ports:
        port.peer = peers.get(port.pk)
    return render(request, 'netcontrol/device_detail.html', {
        'asset': asset, 'status': status, 'status_label': STATUS_LABELS.get(status, status), 'can_edit': access.can_edit(request.user),
        'system': asset.snapshot.get('system', {}), 'dhcp': asset.snapshot.get('dhcp'), 'snapshot': asset.snapshot,
        'printer': printers.describe(asset.snapshot['printer']) if asset.snapshot.get('printer') else None,
        'usage': printers.usage(asset) if asset.kind == 'printer' else None,
        'host': asset.host_data(), 'issues': issues(asset) if status in ('online', 'degraded') else [],
        'place': origin_of(asset, access.visible_assets(request.user)),
        'ports': ports, 'logs': asset.logs.all()[:50],
        'incidents': schedule.relevant(asset.incidents.select_related('interface', 'asset')[:30], timezone.now())})


@login_required
@editor
@require_POST
def critical_ports(request, pk):
    asset = get_object_or_404(access.visible_assets(request.user), pk=pk)
    chosen = {int(v) for v in request.POST.getlist('critical') if v.isascii() and v.isdigit()}
    with transaction.atomic():
        ports = list(asset.interfaces.select_for_update())
        changed = [p for p in ports if p.critical != (p.pk in chosen)]
        for port in changed:
            port.critical = not port.critical
            port.save(update_fields=['critical'])
        if changed:
            record('netcontrol_critical_ports', asset, {'criticas': [p.name for p in ports if p.critical]}, request.user.get_username())
    messages.success(request, 'Portas críticas atualizadas.')
    return redirect('netcontrol-device', asset.pk)


@login_required
@administrator
@never_cache
def agents(request):
    token = None
    form = AgentForm(request.POST if request.method == 'POST' and 'revoke' not in request.POST else None)
    if request.method == 'POST' and 'revoke' in request.POST:
        raw = request.POST['revoke']
        agent = get_object_or_404(CollectorAgent.objects.select_related('api_key'), pk=raw if raw.isascii() and raw.isdigit() else 0)
        agent.api_key.enabled = False
        agent.api_key.save(update_fields=['enabled'])
        messages.success(request, f'Token do agente “{agent.name}” revogado.')
        return redirect('netcontrol-agents')
    if request.method == 'POST' and form.is_valid():
        token = secrets.token_urlsafe(32)
        with transaction.atomic():
            # No flow scopes: this key only works in the NetControl API.
            agent = form.save(commit=False)
            agent.api_key = ApiKey.objects.create(name=f'netcontrol: {agent.name}'[:100], can_read=False, can_ingest=False,
                                                  digest=hashlib.sha256(token.encode()).hexdigest())
            agent.save()
            form.save_m2m()
            record('netcontrol_agent_create', agent, {'nome': agent.name, 'empresas': [c.code for c in agent.companies.all()],
                   'enviar': agent.can_ingest, 'consultar': agent.can_read, 'credenciais': agent.deliver_credentials}, request.user.get_username())
        form = AgentForm()
    return render(request, 'netcontrol/agents.html', {
        'form': form, 'token': token, 'agents': CollectorAgent.objects.select_related('api_key').prefetch_related('companies')})
