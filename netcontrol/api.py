"""API REST /api/v1/netcontrol/: ingestão do agente, inventário e estado atual."""
import hashlib
import json
from functools import wraps

from django.core.exceptions import RequestDataTooBig
from django.db import transaction
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from .access import visible_assets
from .attention import review
from .audit import record
from .crypto import CredentialError
from .ingest import BIG, MAX_SAMPLES, SampleError, clean_sample, digest_of, finish_batch, number, record_sample, section, text
from .models import CollectorAgent, NetworkAsset
from .status import panel


def reply(data, status=200):
    response = JsonResponse(data, status=status)
    response['Cache-Control'] = 'private, no-store'
    return response


def authorize(*scopes, session=False):
    """Token com um dos escopos NetControl ou, quando permitido, sessão do navegador."""
    def decorator(view):
        @wraps(view)
        def inner(request, *args, **kwargs):
            request.agent = None
            header = request.headers.get('Authorization', '')
            if session and not header and request.user.is_authenticated:
                request.assets = visible_assets(request.user)
                return view(request, *args, **kwargs)
            token = header.removeprefix('Bearer ').strip() if header.startswith('Bearer ') else ''
            agent = CollectorAgent.objects.filter(api_key__digest=hashlib.sha256(token.encode()).hexdigest(),
                                                  api_key__enabled=True).first() if token else None
            if not agent or not any(getattr(agent, scope) for scope in scopes):
                return reply({'error': 'Token inválido ou sem permissão'}, 401)
            request.agent = agent
            request.assets = NetworkAsset.objects.select_related('company', 'site').filter(company__in=agent.companies.all())
            return view(request, *args, **kwargs)
        return inner
    return decorator


class BatchError(ValueError):
    """Erro do lote com mensagem própria, segura para devolver ao agente."""


def reject_constant(value):
    raise BatchError('Número inválido no JSON')


@csrf_exempt
@authorize('can_ingest')
def ingest(request):
    if request.method != 'POST':
        return reply({'error': 'Use POST'}, 405)
    now = timezone.now()
    try:
        payload = json.loads(request.body, parse_constant=reject_constant)
        if not isinstance(payload, dict) or not isinstance(payload.get('samples'), list):
            raise BatchError('Envie um objeto com a lista samples')
        if len(payload['samples']) > MAX_SAMPLES:
            raise BatchError(f'Máximo de {MAX_SAMPLES} coletas por envio')
        info = payload.get('agent') or {}
        if not isinstance(info, dict):
            raise BatchError('agent deve ser objeto')
        depth = info.get('queue_depth', 0)
        if type(depth) is not int or not 0 <= depth <= 2147483647:
            raise BatchError('queue_depth inválido')
        contact = {'last_seen': now, 'version': text(info, 'version', 30), 'hostname': text(info, 'hostname', 100), 'queue_depth': depth}
    except RequestDataTooBig:
        return reply({'error': 'Envio maior que 1 MB; divida em lotes menores'}, 413)
    except (BatchError, SampleError) as error:
        return reply({'error': str(error)}, 400)
    except (ValueError, RecursionError):
        return reply({'error': 'JSON inválido'}, 400)
    allowed = set(request.assets.filter(enabled=True, collection_mode='agent').exclude(protocol='none').values_list('pk', flat=True))
    accepted, duplicates, rejected, stamps = [], [], [], {}
    # One bad sample must never block the others nor stay in the agent queue forever.
    for raw in payload['samples']:
        reference = str(raw.get('event_id'))[:64] if isinstance(raw, dict) else None
        try:
            data = clean_sample(raw, now)
            device = raw.get('device_id')
            if type(device) is not int or device not in allowed:
                raise SampleError('device', 'Equipamento desconhecido, inativo ou fora do escopo do token')
            created = record_sample(device, data, digest_of(raw), request.agent, now)
            (accepted if created else duplicates).append(reference)
            # Duplicates too: a previous attempt may have stopped before consolidating.
            stamps.setdefault(device, []).append(data['collected_at'])
        except SampleError as error:
            rejected.append({'event_id': reference, 'code': error.code, 'error': str(error)})
    finish_batch(stamps, now)
    CollectorAgent.objects.filter(pk=request.agent.pk).update(**contact)
    return reply({'accepted': accepted, 'duplicates': duplicates, 'rejected': rejected, 'server_time': now.isoformat()})


def clean_host(raw):
    if not isinstance(raw, dict):
        raise BatchError('Envie um objeto')
    disks = []
    for item in section(raw, 'disks', list, 30):
        total, free = number(item, 'total', 1, BIG, True), number(item, 'free', 0, BIG, True)
        if total is None or free is None or free > total:
            raise BatchError('Disco com tamanho inválido')
        disks.append({'name': text(item, 'name', 60, True), 'total': total, 'free': free, 'percent': round(100 * (total - free) / total, 1)})
    return {'cpu_percent': number(raw, 'cpu_percent', 0, 100), 'memory_percent': number(raw, 'memory_percent', 0, 100),
            'uptime_seconds': number(raw, 'uptime_seconds', 0, BIG, True), 'os': text(raw, 'os', 120), 'hostname': text(raw, 'hostname', 100), 'disks': disks}


@csrf_exempt
@authorize('device_id')
def host(request):
    """CPU, memória e discos enviados pelo agente instalado no próprio servidor."""
    if request.method != 'POST':
        return reply({'error': 'Use POST'}, 405)
    try:
        payload = json.loads(request.body, parse_constant=reject_constant)
        data = clean_host(payload)
    except RequestDataTooBig:
        return reply({'error': 'Envio maior que 1 MB'}, 413)
    except (BatchError, SampleError) as error:
        return reply({'error': str(error)}, 400)
    except (ValueError, RecursionError):
        return reply({'error': 'JSON inválido'}, 400)
    now = timezone.now()
    with transaction.atomic():
        asset = NetworkAsset.objects.select_for_update(of=('self',)).select_related('company').get(pk=request.agent.device_id)
        asset.host, asset.host_at = data, now
        review(asset, now, now)
        asset.save(update_fields=['host', 'host_at', 'attention_streak'])
    CollectorAgent.objects.filter(pk=request.agent.pk).update(last_seen=now, hostname=data['hostname'], version=text(payload, 'version', 30))
    return reply({'ok': True})


def describe(asset):
    return {'id': asset.pk, 'name': asset.name, 'kind': asset.kind, 'company': asset.company.code if asset.company_id else None,
            'location': asset.location, 'criticality': asset.criticality, 'ip': asset.ip, 'protocol': asset.protocol,
            'collection_mode': asset.collection_mode, 'port': asset.effective_port, 'web_port': asset.web_port,
            'web_https': asset.web_https, 'expected_interval': asset.expected_interval, 'enabled': asset.enabled,
            'has_credentials': asset.has_secret}


@authorize('can_read', 'can_ingest', session=True)
def devices(request):
    if request.method != 'GET':
        return reply({'error': 'Use GET'}, 405)
    now = timezone.now()
    agent = request.agent
    if request.GET.get('credentials') != '1':
        return reply({'devices': [describe(a) for a in request.assets], 'server_time': now.isoformat()})
    if not agent or not agent.can_ingest or not agent.deliver_credentials:
        return reply({'error': 'Token sem permissão para receber credenciais'}, 403)
    if not request.is_secure():
        return reply({'error': 'Credenciais somente por HTTPS'}, 403)
    rows, versions = [], []
    for asset in request.assets.filter(enabled=True, collection_mode='agent').exclude(protocol='none').order_by('pk'):
        row = {**describe(asset), 'username': asset.username, 'verify_tls': asset.verify_tls,
               'snmp_auth': asset.snmp_auth, 'snmp_priv': asset.snmp_priv, 'credentials': {}}
        try:
            row['credentials'] = asset.get_credentials()
        except CredentialError as error:
            row['credentials_error'] = str(error)
        rows.append(row)
        versions.append([asset.pk, str(asset.secret_updated_at)])
    # The agent asks every few minutes: audit each new set delivered, not each request.
    fingerprint = digest_of(versions)
    with transaction.atomic():
        if CollectorAgent.objects.filter(pk=agent.pk).exclude(credentials_fingerprint=fingerprint).update(credentials_fingerprint=fingerprint):
            record('netcontrol_credentials_delivered', agent, {'equipamentos': [v[0] for v in versions]}, f'agente {agent.name}')
    CollectorAgent.objects.filter(pk=agent.pk).update(last_seen=now)
    return reply({'devices': rows, 'server_time': now.isoformat()})


@authorize('can_read', session=True)
def status(request):
    if request.method != 'GET':
        return reply({'error': 'Use GET'}, 405)
    company = request.GET.get('company', '')
    return reply(panel(request.assets.filter(company__code=company) if company else request.assets))
