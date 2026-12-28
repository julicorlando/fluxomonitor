import os
from datetime import timedelta
from io import StringIO
from unittest.mock import Mock, patch

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from flow.models import AuditLog
from helpdesk.models import Company

from .collector import CentralCollector, pending, reader
from .crypto import CredentialError
from .models import NetworkAsset
from .testing import asset, user


class NetworkAssetCreateTests(TestCase):
    def setUp(self):
        self.user = user('netcontrol-staff', 'PDU', is_staff=True)
        self.data = {
            'name': 'Switch teste', 'kind': 'switch', 'company': Company.objects.get(code='PDU').pk, 'ip': '192.168.0.2',
            'collection_mode': 'agent', 'protocol': 'snmp', 'community': 'leitura-secreta', 'criticality': 'high',
            'expected_interval': 60, 'latency_alert_ms': 100, 'sla_target': '99.5', 'enabled': 'on',
        }

    def post(self, asset=None, **changes):
        url = reverse('netcontrol-device-edit', args=[asset.pk]) if asset else reverse('netcontrol-asset-create')
        return self.client.post(url, {**self.data, **changes})

    def test_create_page_requires_operator(self):
        self.assertEqual(self.client.get(reverse('netcontrol-asset-create')).status_code, 302)
        self.client.force_login(user('leitor', 'PDU'))
        self.assertEqual(self.client.get(reverse('netcontrol-asset-create')).status_code, 302)
        self.assertEqual(self.post().status_code, 302)
        self.assertFalse(NetworkAsset.objects.exists())

    def test_credential_is_encrypted_and_never_rendered_or_audited(self):
        self.client.force_login(self.user)
        self.assertEqual(self.post().status_code, 302)
        asset = NetworkAsset.objects.get(name='Switch teste')
        self.assertNotIn('leitura-secreta', asset.secret_ciphertext)
        self.assertEqual(asset.get_credentials(), {'community': 'leitura-secreta'})
        self.client.force_login(user('chefe', is_staff=True, is_superuser=True))
        for url in (reverse('netcontrol-device-edit', args=[asset.pk]), reverse('netcontrol-device', args=[asset.pk]), reverse('netcontrol-devices'),
                    '/api/v1/netcontrol/devices/', '/api/v1/netcontrol/status/', '/netcontrol/topology.json', '/audit/',
                    '/diagnostics/', f'/admin/netcontrol/networkasset/{asset.pk}/change/'):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200, url)
            self.assertNotContains(response, 'leitura-secreta')
            self.assertNotContains(response, asset.secret_ciphertext)
        self.assertNotIn('leitura-secreta', str(list(AuditLog.objects.values())))
        self.assertTrue(AuditLog.objects.filter(object_type='NetworkAsset', action='create', actor='netcontrol-staff').exists())

    def test_rejected_form_does_not_return_the_typed_secret(self):
        self.client.force_login(self.user)
        response = self.post(ip='8.8.8.8')
        self.assertContains(response, 'Endereço público aceita somente', status_code=400)
        self.assertNotContains(response, 'leitura-secreta', status_code=400)

    def test_blank_secret_keeps_it_but_new_address_requires_it_again(self):
        self.client.force_login(self.user)
        self.post()
        asset = NetworkAsset.objects.get()
        self.assertEqual(self.post(asset, name='Renomeado', community='').status_code, 302)
        asset.refresh_from_db()
        self.assertEqual((asset.name, asset.get_credentials()), ('Renomeado', {'community': 'leitura-secreta'}))
        self.assertContains(self.post(asset, ip='192.168.0.99', community=''), 'Digite novamente', status_code=400)
        asset.refresh_from_db()
        self.assertEqual(asset.ip, '192.168.0.2')
        self.assertEqual(self.post(asset, protocol='http_icmp', community='').status_code, 302)
        asset.refresh_from_db()
        self.assertFalse(asset.has_secret)

    def test_snmpv3_requires_each_key(self):
        self.client.force_login(self.user)
        v3 = {'protocol': 'snmpv3', 'username': 'monitor', 'snmp_auth': 'SHA', 'snmp_priv': 'AES', 'community': ''}
        self.assertContains(self.post(**v3, auth_key='autenticacao'), 'Informe a credencial', status_code=400)
        self.assertEqual(self.post(**v3, auth_key='autenticacao', priv_key='privacidade').status_code, 302)
        self.assertEqual(NetworkAsset.objects.get().get_credentials(), {'auth_key': 'autenticacao', 'priv_key': 'privacidade'})

    def test_server_variables_are_limited_to_administrators_and_prefixes(self):
        central = {'collection_mode': 'central', 'community': ''}
        self.client.force_login(self.user)
        self.assertEqual(self.post(**central, credential_env='CRED_SG2').status_code, 400)
        self.client.force_login(user('chefe', is_staff=True, is_superuser=True))
        self.assertContains(self.post(**central, credential_env='SECRET_KEY'), 'NETCONTROL_', status_code=400)
        self.assertEqual(self.post(**central, credential_env='CRED_SG2').status_code, 302)
        # The operator can edit it, but cannot point the shared credential elsewhere.
        asset = NetworkAsset.objects.get()
        self.client.force_login(self.user)
        self.assertEqual(self.post(asset, **central, name='Outro nome').status_code, 302)
        self.assertContains(self.post(asset, **central, ip='192.168.0.50'), 'administrador', status_code=400)
        asset.refresh_from_db()
        self.assertEqual((asset.ip, asset.credential_env), ('192.168.0.2', 'CRED_SG2'))

    def test_changed_secret_key_reports_unreadable_credential(self):
        item = asset(secret={'community': 'leitura-secreta'})
        with self.settings(SECRET_KEY='outra-chave'):
            with self.assertRaises(CredentialError) as failure:
                item.get_credentials()
        self.assertNotIn('leitura-secreta', str(failure.exception))


class CentralCollectionTests(TestCase):
    ANSWER = {'icmp': True, 'packet_loss': 0.0, 'latency_ms': 1.2}
    SILENCE = {'icmp': False, 'packet_loss': 100.0, 'latency_ms': None}
    DATA = {'system': {'uptime_seconds': 10}, 'ports': [
        {'index': 1, 'name': 'port 1', 'status': 'online', 'physical': True, 'mac': '', 'speed_bps': 10 ** 9, 'rx': 0, 'tx': 0, 'err': 0, 'crc': 0},
        {'index': 2, 'name': 'port 2', 'status': 'offline', 'physical': True, 'mac': '', 'speed_bps': 0, 'rx': 0, 'tx': 0, 'err': 0, 'crc': 0}]}

    def setUp(self):
        self.asset = asset('Switch Intelbras', collection_mode='central', credential_env='CRED_SG2', ip='192.168.0.2')
        self.collector = CentralCollector()

    def collect(self, *assets, ping=None, snmp=None, env='comunidade-do-servidor'):
        replies = ping if callable(ping) else lambda *a: dict(ping or self.ANSWER)
        with patch.object(reader, 'ping', side_effect=replies), patch.dict(os.environ, {'CRED_SG2': env}), \
                patch.object(reader, 'collect_snmp', side_effect=snmp or [self.DATA] * 9) as query:
            results = self.collector.collect(list(assets or [self.asset]))
        self.asset.refresh_from_db()
        return results, query

    def test_snmp_with_server_variable_updates_panel_ports_and_history(self):
        _, query = self.collect()
        self.assertEqual(query.call_args.args[0]['credentials'], {'community': 'comunidade-do-servidor'})
        self.assertEqual((self.asset.last_status, self.asset.snapshot['latency_ms']), ('online', 1.2))
        self.assertEqual(list(self.asset.interfaces.order_by('index').values_list('status', flat=True)), ['online', 'offline'])
        self.assertTrue(self.asset.checks.get().successful)
        self.collect()
        self.assertEqual((self.asset.samples.count(), self.asset.checks.count()), (2, 1))

    def test_encrypted_credential_has_priority(self):
        self.asset.set_credentials({'community': 'cifrada'})
        self.asset.save()
        _, query = self.collect()
        self.assertEqual(query.call_args.args[0]['credentials'], {'community': 'cifrada'})

    def test_missing_or_forbidden_variable_keeps_ping_without_querying(self):
        for name, env, text in (('CRED_SG2', '', 'não disponível'), ('SECRET_KEY', 'x', 'não permitida')):
            self.asset.credential_env = name
            _, query = self.collect(env=env)
            query.assert_not_called()
            self.assertEqual(self.asset.last_status, 'online')
            self.assertIn(text, self.asset.last_error)

    def test_devices_without_credentials_are_monitored_by_ping(self):
        plain = asset('MikroTik', kind='router', protocol='http_icmp', collection_mode='central', ip='192.168.30.1')
        self.collect(plain)
        plain.refresh_from_db()
        self.assertEqual((plain.last_status, plain.last_error), ('online', ''))

    def test_failed_query_is_degraded_and_never_downtime(self):
        self.collect(snmp=reader.AgentError('SNMP sem resposta'))
        self.assertEqual((self.asset.last_status, self.asset.last_error), ('degraded', 'SNMP sem resposta'))
        self.assertFalse(self.asset.incidents.exists())

    def test_router_outage_does_not_blame_the_switches(self):
        router = asset('MikroTik', kind='router', protocol='http_icmp', collection_mode='central', ip='192.168.30.1')
        failure = reader.AgentError('SNMP sem resposta')
        self.collect(self.asset, router, ping=self.SILENCE, snmp=failure)
        router.refresh_from_db()
        self.assertEqual((router.last_status, self.asset.last_status), ('offline', 'error'))
        self.assertEqual(self.asset.samples.get().state, 'unknown')
        # With the router answering, a silent switch is a real outage.
        self.collect(self.asset, router, ping=lambda ip, count: dict(self.ANSWER if ip == router.ip else self.SILENCE), snmp=failure)
        self.assertEqual(self.asset.last_status, 'offline')

    def test_only_due_server_devices_are_selected(self):
        asset('Do agente', ip='192.168.0.9')
        self.assertEqual(pending(), [self.asset])
        self.collect()
        self.assertEqual(pending(), [])
        self.assertEqual(pending(timezone.now() + timedelta(seconds=61)), [self.asset])

    def test_unexpected_error_reaches_neither_log_nor_other_devices(self):
        other = asset('Outro', protocol='http_icmp', collection_mode='central', ip='192.168.0.8')
        with self.assertLogs('netcontrol.collector', 'ERROR') as logs:
            results, _ = self.collect(self.asset, other, snmp=RuntimeError('comunidade-do-servidor'))
        self.assertNotIn('comunidade-do-servidor', str(logs.output))
        self.assertEqual(list(results), [other.pk])

    def test_routeros_rest_uses_the_same_fields(self):
        router = asset('REST', secret={'password': 'senha'}, kind='router', protocol='routeros', username='monitor',
                       collection_mode='central', ip='192.168.30.1')
        replies = [Mock(json=Mock(return_value={'uptime': '1h', 'cpu-load': '3'})),
                   Mock(json=Mock(return_value=[{'.id': '*1', 'name': 'ether1', 'type': 'ether', 'running': 'true'}]))]
        with patch('requests.get', side_effect=replies):
            self.collect(router)
        router.refresh_from_db()
        self.assertEqual((router.last_status, router.interfaces.get().name, router.snapshot['system']['cpu_percent']), ('online', 'ether1', 3.0))

    def test_command_runs_one_round(self):
        with patch.object(reader, 'ping', return_value=dict(self.ANSWER)), patch.object(reader, 'collect_snmp', return_value=self.DATA):
            call_command('poll_network', stdout=StringIO())
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.last_status, 'online')
