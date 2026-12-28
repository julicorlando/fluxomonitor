from django.test import TestCase
from django.urls import reverse
from unittest.mock import patch
import os

from flow.models import AuditLog
from helpdesk.models import Company

from .models import NetworkAsset, Site
from .management.commands.poll_network import poll_snmp_asset, Command
from .crypto import CredentialError
from .testing import asset, user
from .snmp import SnmpPollError, collect_snmp, parse_interface_table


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
        self.assertContains(response, 'endereço privado', status_code=400)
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


class SnmpCollectionTests(TestCase):
    def setUp(self):
        self.site = Site.objects.create(name='Unidade SNMP')
        self.asset = NetworkAsset.objects.create(
            name='Switch Intelbras', kind='switch', site=self.site,
            ip='192.168.0.2', protocol='snmp', credential_env='CRED_SG2',
            enabled=True,
        )

    @patch('netcontrol.management.commands.poll_network.collect_snmp')
    def test_snmp_poll_updates_asset_interfaces_and_history(self, collect):
        collect.return_value = {
            'system_description': 'Intelbras SG 2404 PoE',
            'interfaces': [
                {'index': 1, 'name': 'GigabitEthernet1/0/1', 'status': 'online',
                 'speed_bps': 1000000000, 'mac': '58:10:8C:74:C3:E1'},
                {'index': 2, 'name': 'GigabitEthernet1/0/2', 'status': 'offline',
                 'speed_bps': 1000000000, 'mac': '58:10:8C:74:C3:E2'},
            ],
        }
        with patch.dict(os.environ, {'CRED_SG2': 'test-community-do-not-log'}):
            Command().handle(asset=self.asset.pk)

        self.asset.refresh_from_db()
        self.assertEqual(self.asset.last_status, 'online')
        self.assertIsNotNone(self.asset.last_checked)
        self.assertEqual(self.asset.samples.get().state, 'up')
        self.assertEqual(self.asset.interfaces.count(), 2)
        self.assertEqual(self.asset.interfaces.get(index=1).status, 'online')
        self.assertEqual(self.asset.interfaces.get(index=2).status, 'offline')
        self.assertTrue(self.asset.checks.latest('created_at').successful)
        self.assertNotIn('test-community-do-not-log', self.asset.checks.latest('created_at').detail)

    def test_missing_environment_community_fails_without_network_request(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop('CRED_SG2', None)
            with patch('netcontrol.management.commands.poll_network.collect_snmp') as collect:
                with self.assertRaisesMessage(ValueError, 'não disponível no coletor'):
                    poll_snmp_asset(self.asset)
                Command().handle(asset=self.asset.pk)
                collect.assert_not_called()
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.last_status, 'error')
        # A failed central query is inconclusive and never counts as downtime.
        self.assertEqual(self.asset.samples.get().state, 'unknown')
        self.assertFalse(self.asset.incidents.exists())

    def test_central_collector_never_reads_other_server_variables(self):
        self.asset.credential_env = 'SECRET_KEY'
        with patch.dict(os.environ, {'SECRET_KEY': 'chave-do-servidor'}), patch('netcontrol.management.commands.poll_network.collect_snmp') as collect:
            with self.assertRaisesMessage(ValueError, 'não permitida'):
                poll_snmp_asset(self.asset)
            collect.assert_not_called()

    def test_agent_devices_are_not_polled_by_the_server(self):
        NetworkAsset.objects.update(collection_mode='agent')
        with patch('netcontrol.management.commands.poll_network.collect_snmp') as collect:
            Command().handle(asset=None)
            collect.assert_not_called()

    def test_snmp_collection_rejects_public_addresses(self):
        with self.assertRaises(SnmpPollError):
            collect_snmp('8.8.8.8', 'community-is-never-logged')

    def test_interface_table_parser_reads_port_name_status_speed_and_mac(self):
        class Value:
            def __init__(self, value): self.value = value
            def prettyPrint(self): return str(self.value)
            def __int__(self): return int(self.value)
            def asOctets(self): return bytes.fromhex(self.value)

        result = parse_interface_table([
            ('1.3.6.1.2.1.2.2.1.2.1', Value('GigabitEthernet1/0/1')),
            ('1.3.6.1.2.1.2.2.1.5.1', Value(1000000000)),
            ('1.3.6.1.2.1.2.2.1.6.1', Value('58108c74c3e1')),
            ('1.3.6.1.2.1.2.2.1.8.1', Value(1)),
            ('1.3.6.1.2.1.2.2.1.2.2', Value('GigabitEthernet1/0/2')),
            ('1.3.6.1.2.1.2.2.1.8.2', Value(2)),
            ('1.3.6.1.2.1.1.1.0', Value('not-an-ifTable-object')),
        ])
        self.assertEqual(result, [
            {'index': 1, 'name': 'GigabitEthernet1/0/1', 'speed_bps': 1000000000,
             'mac': '58:10:8C:74:C3:E1', 'status': 'online'},
            {'index': 2, 'name': 'GigabitEthernet1/0/2', 'status': 'offline'},
        ])
