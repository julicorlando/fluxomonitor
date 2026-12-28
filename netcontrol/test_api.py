import json
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from flow.models import ApiKey, AuditLog, NotificationConfig, SystemNotice

from .management.commands.monitor_network import check_silence, prune
from .models import CollectorAgent, DeviceSample, HourlyStat, Interface, InterfaceDaily, NetworkIncident
from .testing import agent, asset, port, sample, user

INGEST, DEVICES, STATUS = (f'/api/v1/netcontrol/{name}/' for name in ('ingest', 'devices', 'status'))


class ApiTestCase(TestCase):
    def setUp(self):
        self.asset = asset(secret={'community': 'leitura-secreta'})
        self.agent = agent()

    def auth(self, token='token-agente'):
        return {'Authorization': 'Bearer ' + token}

    def send(self, *samples, token='token-agente', body=None):
        return self.client.post(INGEST, body if body is not None else json.dumps({'agent': {'version': '1.0.0', 'hostname': 'pc-rede', 'queue_depth': 3},
                                'samples': samples}), content_type='application/json', headers=self.auth(token))


class IngestTests(ApiTestCase):
    def test_token_scopes_are_isolated_from_the_flow_api(self):
        self.assertEqual(self.client.post(INGEST, '{}', content_type='application/json').status_code, 401)
        self.assertEqual(self.send(token='errado').status_code, 401)
        self.assertEqual(self.client.get('/api/v1/devices/', headers=self.auth()).status_code, 401)
        self.assertEqual(self.client.post('/api/v1/ingest/', '{}', content_type='application/json', headers=self.auth()).status_code, 401)
        # A general flow token gains no access to the network, even with both scopes.
        import hashlib
        ApiKey.objects.create(name='fluxo', digest=hashlib.sha256(b'fluxo').hexdigest(), can_read=True, can_ingest=True)
        self.assertEqual(self.send(token='fluxo').status_code, 401)
        self.assertEqual(self.client.get(STATUS, headers=self.auth('fluxo')).status_code, 401)
        self.assertEqual(self.client.get(STATUS, headers=self.auth()).status_code, 401)
        ApiKey.objects.filter(pk=self.agent.api_key_id).update(enabled=False)
        self.assertEqual(self.send(sample(self.asset)).status_code, 401)
        self.assertEqual(self.client.get(INGEST, headers=self.auth()).status_code, 401)

    def test_browser_session_cannot_ingest(self):
        self.client.force_login(user('chefe', is_staff=True, is_superuser=True))
        self.assertEqual(self.client.post(INGEST, '{}', content_type='application/json').status_code, 401)

    def test_repeated_sample_is_acknowledged_once(self):
        item = sample(self.asset, interfaces=[port(1, errors=4, rx_bps=10)])
        self.assertEqual(self.send(item).json()['accepted'], [item['event_id']])
        again = self.send(item, item).json()
        self.assertEqual((again['accepted'], again['duplicates']), ([], [item['event_id']] * 2))
        self.assertEqual(DeviceSample.objects.count(), 1)
        self.assertEqual(InterfaceDaily.objects.get().errors, 4)
        changed = {**item, 'checks': {**item['checks'], 'latency_ms': 99}}
        self.assertEqual(self.send(changed).json()['rejected'][0]['code'], 'conflict')
        self.agent.refresh_from_db()
        self.assertEqual((self.agent.hostname, self.agent.version, self.agent.queue_depth), ('pc-rede', '1.0.0', 3))

    def test_future_and_expired_samples_do_not_block_the_batch(self):
        now = timezone.now()
        good = sample(self.asset, now - timedelta(minutes=1))
        result = self.send(sample(self.asset, now + timedelta(minutes=10)), good, sample(self.asset, now - timedelta(days=31))).json()
        self.assertEqual(result['accepted'], [good['event_id']])
        self.assertEqual([r['code'] for r in result['rejected']], ['future', 'expired'])

    def test_devices_outside_the_token_scope_are_rejected(self):
        others = [asset('Outra empresa', 'SC'), asset('Inativo', enabled=False), asset('Central', collection_mode='central'), asset('Sem empresa', None)]
        result = self.send(*[sample(a) for a in others], {**sample(self.asset), 'device_id': 999999}).json()
        self.assertEqual([r['code'] for r in result['rejected']], ['device'] * 5)
        self.assertEqual(len({r['error'] for r in result['rejected']}), 1)
        self.assertFalse(DeviceSample.objects.exists())

    def test_malformed_values_are_rejected_without_server_error(self):
        base = sample(self.asset)
        bad = [None, {}, {**base, 'event_id': 'x'}, {**base, 'event_id': 5}, {**base, 'collected_at': '2026-01-01T00:00:00'},
               {**base, 'collected_at': '2026-99-99T00:00:00Z'}, {**base, 'checks': []}, {**base, 'checks': {'icmp': 1}},
               {**base, 'checks': {'packet_loss': 101}}, {**base, 'checks': {'latency_ms': 10 ** 400}}, {**base, 'checks': {'latency_ms': True}},
               {**base, 'interfaces': [port(1), port(1)]}, {**base, 'interfaces': [port(1, 'talvez')]}, {**base, 'interfaces': ['x']},
               {**base, 'interfaces': [port(1, speed_bps=2 ** 64)]}, {**base, 'system': {'uptime_seconds': -1}}, {**base, 'logs': [{'at': 'ontem', 'message': 'x'}]},
               {**base, 'device_id': str(self.asset.pk)}, {**base, 'device_id': True}]
        result = self.send(*bad)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(len(result.json()['rejected']), len(bad))
        for body in ('', '[]', '{', '{"samples": 1}', '{"samples": [], "agent": 3}', '{"samples": [NaN]}', json.dumps({'samples': [{}] * 101})):
            self.assertEqual(self.send(body=body).status_code, 400, body[:30])
        self.assertEqual(self.send(body='{"samples":"' + 'x' * 1_100_000 + '"}').status_code, 413)

    def test_hostile_text_is_stored_safely(self):
        item = sample(self.asset, interfaces=[port(1, name='ether\x00\ud800<script>')])
        self.assertEqual(len(self.send(item).json()['accepted']), 1)
        self.assertEqual(Interface.objects.get().name, 'ether ?<script>')
        self.client.force_login(user('leitor', 'PDU'))
        self.assertNotContains(self.client.get(f'/netcontrol/devices/{self.asset.pk}/'), '<script>alert')
        self.assertContains(self.client.get(f'/netcontrol/devices/{self.asset.pk}/'), '&lt;script&gt;')

    def test_routeros_telemetry_reaches_the_live_panel(self):
        now = timezone.now()
        self.send(sample(self.asset, now, checks={'management': True}, system={'uptime_seconds': 90061, 'cpu_percent': 12, 'memory_percent': 40.5, 'temperature_c': 41, 'voltage_v': 24.1},
            interfaces=[port(1, rx_bps=1000, tx_bps=500, speed_bps=10 ** 9), port(2, 'offline'), port(9, physical=False, rx_bps=7)],
            dhcp={'total': 10, 'bound': 8, 'critical': [{'address': '192.168.0.10', 'comment': 'critico PDV', 'status': 'waiting'}]},
            logs=[{'at': now.isoformat(), 'topics': 'error', 'message': 'falha'}]))
        self.client.force_login(user('leitor', 'PDU'))
        data = self.client.get(STATUS).json()
        device = data['devices'][0]
        self.assertEqual((device['status'], device['rx_bps'], device['system']['cpu_percent'], len(device['ports'])), ('online', 1000, 12, 2))
        self.assertEqual((data['summary']['ports_up'], data['summary']['ports_total']), (1, 2))
        self.assertEqual(device['dhcp']['critical'][0]['comment'], 'critico PDV')
        self.assertContains(self.client.get(f'/netcontrol/devices/{self.asset.pk}/'), 'critico PDV')


class CredentialDeliveryTests(ApiTestCase):
    def get(self, token='token-agente', secure=True, credentials='1'):
        return self.client.get(DEVICES, {'credentials': credentials}, headers=self.auth(token), secure=secure)

    def test_delivery_needs_explicit_permission_and_https(self):
        self.assertEqual(self.get().status_code, 403)
        CollectorAgent.objects.update(deliver_credentials=True)
        self.assertEqual(self.get(secure=False).status_code, 403)
        response = self.get()
        self.assertEqual(response.json()['devices'][0]['credentials'], {'community': 'leitura-secreta'})
        self.assertIn('no-store', response['Cache-Control'])
        self.get()
        logs = AuditLog.objects.filter(action='netcontrol_credentials_delivered')
        self.assertEqual(logs.count(), 1)
        self.assertNotIn('leitura-secreta', str(logs.get().changes))

    def test_only_own_companies_and_never_for_sessions(self):
        CollectorAgent.objects.update(deliver_credentials=True)
        asset('Outra', 'SC', secret={'community': 'segredo-sc'})
        self.assertNotContains(self.get(), 'segredo-sc')
        self.assertNotContains(self.get(credentials=''), 'leitura-secreta')
        self.client.force_login(user('chefe', is_staff=True, is_superuser=True))
        response = self.client.get(DEVICES, {'credentials': '1'}, secure=True)
        self.assertEqual(response.status_code, 403)

    def test_unreadable_credential_does_not_break_the_inventory(self):
        CollectorAgent.objects.update(deliver_credentials=True)
        type(self.asset).objects.update(secret_ciphertext='corrompido')
        row = self.get().json()['devices'][0]
        self.assertEqual(row['credentials'], {})
        self.assertIn('Cadastre-a novamente', row['credentials_error'])


class IncidentTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        NotificationConfig.objects.create(pk=1, enabled=True, recipient='5581999999999', activated_at=timezone.now())
        self.start = timezone.now() - timedelta(minutes=10)

    def at(self, minute, **extra):
        return self.send(sample(self.asset, self.start + timedelta(minutes=minute), **extra))

    def test_outage_opens_notifies_after_confirmation_and_resolves(self):
        self.at(0)
        self.at(1, icmp=False)
        incident = NetworkIncident.objects.get()
        self.assertEqual((incident.kind, incident.opened_at), ('offline', self.start + timedelta(minutes=1)))
        self.assertFalse(SystemNotice.objects.exists())
        self.at(2, icmp=False)
        self.assertEqual(NetworkIncident.objects.count(), 1)
        self.assertIn('Switch A · PDU', SystemNotice.objects.get().title)
        self.at(4)
        incident.refresh_from_db()
        self.assertEqual(incident.seconds, 180)
        self.assertIsNotNone(SystemNotice.objects.get().resolved_at)
        self.assertEqual(set(AuditLog.objects.filter(object_type='NetworkIncident').values_list('action', flat=True)),
                         {'netcontrol_incident_open', 'netcontrol_incident_resolved'})

    def test_replayed_queue_records_history_without_late_messages(self):
        self.start = timezone.now() - timedelta(hours=5)
        for minute, up in ((0, True), (1, False), (2, False), (3, True)):
            self.at(minute, icmp=up)
        self.assertEqual(NetworkIncident.objects.get().seconds, 120)
        self.assertFalse(SystemNotice.objects.exists())
        # An older sample arriving late cannot rewrite the current state.
        self.at(2.5, icmp=False)
        self.assertEqual(NetworkIncident.objects.count(), 1)
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.last_status, 'online')

    def test_management_failure_is_degraded_not_offline(self):
        self.at(0, checks={'management': False})
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.last_status, 'degraded')
        self.assertFalse(NetworkIncident.objects.exists())

    def test_only_critical_ports_open_incidents_but_every_drop_is_counted(self):
        self.at(0, interfaces=[port(1), port(2)])
        Interface.objects.filter(index=1).update(critical=True)
        self.at(1, interfaces=[port(1, 'offline'), port(2, 'offline')])
        self.assertEqual(NetworkIncident.objects.get().interface.index, 1)
        self.assertEqual(sum(InterfaceDaily.objects.values_list('drops', flat=True)), 2)
        self.at(2, interfaces=[port(1), port(2, 'offline')])
        self.assertIsNotNone(NetworkIncident.objects.get().resolved_at)

    def test_latency_requires_three_consecutive_samples(self):
        slow = {'latency_ms': 250}
        self.at(0, checks=slow), self.at(1, checks=slow), self.at(2), self.at(3, checks=slow), self.at(4, checks=slow)
        self.assertFalse(NetworkIncident.objects.exists())
        self.at(5, checks=slow)
        self.assertEqual(NetworkIncident.objects.get().kind, 'quality')
        self.at(6)
        self.assertIsNotNone(NetworkIncident.objects.get().resolved_at)

    def test_silent_agent_is_missing_data_not_downtime(self):
        self.at(0)
        later = timezone.now() + timedelta(minutes=10)
        check_silence(later)
        check_silence(later)
        self.assertEqual(NetworkIncident.objects.get().kind, 'no_data')
        self.assertIn('Agente', SystemNotice.objects.get().title)
        self.assertEqual(self.asset.__class__.objects.get().live_status(later), 'stale')
        self.assertEqual(sum(HourlyStat.objects.values_list('down_seconds', flat=True)), 0)
        self.at(9)
        self.assertIsNotNone(NetworkIncident.objects.get().resolved_at)

    def test_alert_page_respects_company(self):
        self.at(0, icmp=False)
        self.client.force_login(user('leitor', 'PDU'))
        self.assertContains(self.client.get('/alerts/'), 'Equipamento indisponível · Switch A')
        self.client.force_login(user('alheio', 'SC'))
        self.assertNotContains(self.client.get('/alerts/'), 'Switch A')

    def test_retention_keeps_consolidated_hours(self):
        self.at(0)
        with patch.dict('os.environ', {'NETCONTROL_RAW_DAYS': '1'}):
            prune(timezone.now() + timedelta(days=31))
            self.assertTrue(DeviceSample.objects.exists())
            prune(timezone.now() + timedelta(days=40))
        self.assertFalse(DeviceSample.objects.exists())
        self.assertTrue(HourlyStat.objects.exists())
