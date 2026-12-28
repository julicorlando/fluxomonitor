"""Fábricas compartilhadas pelos testes do NetControl."""
import hashlib
import uuid

from django.contrib.auth import get_user_model
from django.utils import timezone

from flow.models import ApiKey
from helpdesk.models import AgentGrant, Company

from .models import CollectorAgent, NetworkAsset


def company(code):
    # Live server tests flush the companies seeded by migrations.
    return Company.objects.get_or_create(code=code, defaults={'name': code})[0]


def user(name, *codes, **flags):
    account = get_user_model().objects.create_user(name, password='senha-de-teste', **flags)
    for code in codes:
        AgentGrant.objects.create(user=account, company=company(code))
    return account


def asset(name='Switch A', code='PDU', secret=None, **fields):
    values = {'kind': 'switch', 'ip': '192.168.0.1', 'protocol': 'snmp', 'collection_mode': 'agent', **fields}
    item = NetworkAsset(name=name, company=company(code) if code else None, **values)
    if secret:
        item.set_credentials(secret)
    item.save()
    return item


def agent(token='token-agente', codes=('PDU',), **flags):
    key = ApiKey.objects.create(name='agente ' + token, digest=hashlib.sha256(token.encode()).hexdigest(), can_read=False)
    item = CollectorAgent.objects.create(name='Agente ' + token, api_key=key, **flags)
    item.companies.set([company(code) for code in codes])
    return item


def sample(device, at=None, icmp=True, event_id=None, **extra):
    checks = {'icmp': icmp, 'web': None, 'management': None, 'latency_ms': 2.5 if icmp else None, 'packet_loss': 0 if icmp else 100}
    checks.update(extra.pop('checks', {}))
    return {'event_id': event_id or str(uuid.uuid4()), 'device_id': device.pk, 'collected_at': (at or timezone.now()).isoformat(),
            'checks': checks, **extra}


def port(index, status='online', **extra):
    return {'index': index, 'name': f'ether{index}', 'status': status, 'physical': True, **extra}
