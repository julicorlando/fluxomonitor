"""Impressoras, servidores, portas de serviço, descoberta e modo aplicativo."""
import hashlib
import json
import re
import socket
from datetime import timedelta
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from .collector import CentralCollector, reader
from .discovery import guess, is_private, vendor
from .ingest import clean_sample, record_sample
from .models import CollectorAgent, DiscoveredHost, NetworkAsset, NetworkIncident
from .testing import asset, sample, user

PING = {'icmp': True, 'packet_loss': 0.0, 'latency_ms': 1.0}
APP = {'HTTP_USER_AGENT': 'Mozilla/5.0 (Linux; Android 15) GesTiRede/1.0.0'}


def store(device, **extra):
    now = timezone.now()
    record_sample(device.pk, clean_sample(sample(device, now, **extra), now), 'x', now=now)
    device.refresh_from_db()


class ParserTests(SimpleTestCase):
    def test_printer(self):
        data = reader.parse_printer({'pr_error': {1: bytes([0b00000100])}, 'pr_pages': {1: 150321}, 'pr_supply': {1: 'Toner Preto', 2: 'Toner Ciano', 3: 'Fusor'},
            'pr_max': {1: 20000, 2: 100, 3: -2}, 'pr_level': {1: 9000, 2: 5, 3: -3}, 'pr_tray': {1: 'Bandeja 1'}, 'pr_tray_max': {1: 500}, 'pr_tray_level': {1: 0}})
        self.assertEqual((data['pages'], data['errors']), (150321, ['jammed']))
        self.assertEqual([s['percent'] for s in data['supplies']], [45, 5, None])
        self.assertEqual(data['trays'], [{'name': 'Bandeja 1', 'percent': 0, 'empty': True}])

    def test_hosts_are_merged_by_mac(self):
        hosts = reader.parse_hosts([{'mac-address': '00:00:AA:01:02:03', 'address': '192.168.30.92', 'interface': 'vlan30-adm'}, {'mac-address': '00:00:00:00:00:00', 'address': '10.0.0.1'},
                                    {'address': '10.0.0.2'}, {'mac-address': '00:00:AA:01:02:09', 'address': '10.0.0.9', 'complete': 'false'}],
                                   [{'mac-address': '00:00:aa:01:02:03', 'address': '192.168.30.92', 'host-name': 'impressora-02', 'status': 'bound'}],
                                   [{'mac-address': '00:00:AA:01:02:07', 'address': '192.168.0.2', 'identity': 'SW', 'platform': 'MikroTik', 'board': 'CRS'}])
        self.assertEqual([(h['name'], h['ip'], h['interface'], h['platform']) for h in hosts],
                         [('impressora-02', '192.168.30.92', 'vlan30-adm', ''), ('SW', '192.168.0.2', '', 'MikroTik CRS')])

    def test_suggestions(self):
        self.assertIn('xerox', vendor('00:00:AA').lower())
        self.assertEqual(vendor('FF:FF:FE'), '')
        self.assertTrue(is_private('DA:A1:19:00:00:01'))
        for name, kind in (('impressora-02', 'printer'), ('NVR-DOCA', 'nvr'), ('camera hall', 'camera'), ('AP-03', 'ap'), ('notebook-ana', 'other')):
            self.assertEqual(guess(DiscoveredHost(name=name), ''), kind)


class AttentionTests(TestCase):
    def test_low_toner_opens_after_two_reads_and_closes(self):
        printer = asset('Xerox', kind='printer')
        low = {'pages': 10, 'errors': [], 'supplies': [{'name': 'Toner Preto', 'percent': 8, 'empty': False}], 'trays': []}
        store(printer, printer=low)
        self.assertFalse(NetworkIncident.objects.exists())
        store(printer, printer=low)
        self.assertIn('Toner Preto em 8%', NetworkIncident.objects.get(kind='attention').detail)
        store(printer, printer={**low, 'errors': ['jammed']})
        self.assertIn('papel atolado', NetworkIncident.objects.get(kind='attention').detail)
        self.client.force_login(user('consulta', 'PDU'))
        self.assertContains(self.client.get(f'/netcontrol/devices/{printer.pk}/'), 'papel atolado')
        store(printer, printer={**low, 'supplies': [{'name': 'Toner Preto', 'percent': 100, 'empty': False}]})
        self.assertIsNotNone(NetworkIncident.objects.get(kind='attention').resolved_at)
        self.assertEqual(printer.last_status, 'online')

    def test_service_ports(self):
        camera = asset('Câmera', kind='camera', ip='127.0.0.1', protocol='http_icmp', collection_mode='central')
        with socket.create_server(('127.0.0.1', 0)) as opened, socket.create_server(('127.0.0.1', 0)) as other:
            port, closed = opened.getsockname()[1], other.getsockname()[1]
            other.close()
            camera.service_ports = f'{port},{closed}'
            camera.save()
            with patch.object(reader, 'ping', return_value={**PING, 'icmp': False}):
                for _ in range(2):
                    CentralCollector().collect([camera])
        camera.refresh_from_db()
        self.assertEqual((camera.last_status, [s['ok'] for s in camera.snapshot['services']]), ('online', [True, False]))
        self.assertIn(f'porta {closed} sem resposta', NetworkIncident.objects.get(kind='attention').detail)

    def test_service_ports_field(self):
        from .testing import company
        self.client.force_login(user('operador', 'PDU', is_staff=True))
        base = {'name': 'Câmera', 'kind': 'camera', 'company': company('PDU').pk, 'criticality': 'normal', 'ip': '192.168.60.5', 'protocol': 'http_icmp',
                'collection_mode': 'central', 'expected_interval': 60, 'latency_alert_ms': 100, 'sla_target': '99.5', 'enabled': 'on'}
        for value in ('0', '70000', 'abc', '1,2,3,4,5,6'):
            self.assertEqual(self.client.post('/netcontrol/devices/new/', {**base, 'service_ports': value}).status_code, 400, value)
        self.assertEqual(self.client.post('/netcontrol/devices/new/', {**base, 'service_ports': '554, 8000 554'}).status_code, 302)
        self.assertEqual(NetworkAsset.objects.get().services, [554, 8000])


class HostAgentTests(TestCase):
    def setUp(self):
        self.server = asset('Servidor', kind='server', ip='10.0.0.17', protocol='rdp', collection_mode='central')
        self.client.force_login(user('chefe', is_staff=True, is_superuser=True))

    def token(self):
        page = self.client.post(f'/netcontrol/devices/{self.server.pk}/host-token/')
        return re.search(r'<pre>([\w-]{40,})</pre>', page.content.decode()).group(1)

    def send(self, token, **data):
        body = {'hostname': 'SRV', 'os': 'Windows Server', 'cpu_percent': 12.5, 'memory_percent': 60, 'uptime_seconds': 5, 'disks': [{'name': 'C:', 'total': 1000, 'free': 50}], **data}
        return self.client_class().post('/api/v1/netcontrol/host/', json.dumps(body), content_type='application/json', HTTP_AUTHORIZATION=f'Bearer {token}')

    def test_metrics_and_full_disk(self):
        token = self.token()
        self.assertEqual([self.send(token).status_code for _ in range(2)], [200, 200])
        self.assertIn('disco C: com 95% de uso', NetworkIncident.objects.get().detail)
        page = self.client.get(f'/netcontrol/devices/{self.server.pk}/')
        self.assertContains(page, 'Disco C:')
        self.assertContains(page, 'value="95.0"')
        self.assertEqual(self.client.get('/api/v1/netcontrol/status/').json()['devices'][0]['host']['cpu_percent'], 12.5)
        NetworkAsset.objects.update(host_at=timezone.now() - timedelta(hours=1))
        self.assertContains(self.client.get(f'/netcontrol/devices/{self.server.pk}/'), 'não envia dados desde')

    def test_token_only_reports_its_own_server(self):
        token = self.token()
        other = self.client_class()
        header = {'HTTP_AUTHORIZATION': f'Bearer {token}'}
        for url in ('/api/v1/netcontrol/devices/', '/api/v1/netcontrol/devices/?credentials=1', '/api/v1/netcontrol/status/'):
            self.assertEqual(other.get(url, **header).status_code, 401)
        self.assertEqual(other.post('/api/v1/netcontrol/ingest/', '{"samples":[]}', content_type='application/json', **header).status_code, 401)
        self.assertEqual(self.send(token, disks=[{'name': 'C:', 'total': 1, 'free': 2}]).status_code, 400)
        new = self.token()
        self.assertEqual((self.send(token).status_code, self.send(new).status_code), (401, 200))
        self.assertEqual(CollectorAgent.objects.count(), 1)
        self.assertEqual(CollectorAgent.objects.get().api_key.digest, hashlib.sha256(new.encode()).hexdigest())

    def test_only_administrators_create_tokens(self):
        self.client.force_login(user('operador', 'PDU', is_staff=True))
        self.assertEqual(self.client.post(f'/netcontrol/devices/{self.server.pk}/host-token/').status_code, 302)
        self.assertFalse(CollectorAgent.objects.exists())


class DiscoveryTests(TestCase):
    def setUp(self):
        self.router = asset('Roteador', kind='router', ip='192.168.30.1')
        store(self.router, hosts=[{'mac': '00:00:AA:01:02:03', 'ip': '192.168.30.92', 'name': 'impressora-02', 'interface': 'vlan30-adm'},
                                  {'mac': 'DA:A1:19:00:00:01', 'ip': '192.168.70.8', 'name': 'iPhone'}, {'mac': 'xx', 'ip': '1.1.1.1'}])
        self.client.force_login(user('operador', 'PDU', is_staff=True))

    def test_list_filter_ignore_and_prefill(self):
        page = self.client.get('/netcontrol/discovery/')
        self.assertContains(page, 'impressora-02')
        self.assertNotContains(page, 'iPhone')
        self.assertContains(self.client.get('/netcontrol/discovery/?all=1'), 'iPhone')
        self.assertNotContains(self.client.get('/netcontrol/discovery/?kind=camera'), 'impressora-02')
        form = self.client.get(re.search(r'href="(/netcontrol/devices/new/\?[^"]+)"', page.content.decode()).group(1).replace('&amp;', '&'))
        self.assertContains(form, 'value="192.168.30.92"')
        self.assertContains(form, '<option value="printer" selected>')
        self.client.post('/netcontrol/discovery/', {'host': DiscoveredHost.objects.get(ip='192.168.30.92').pk}, follow=True)
        self.assertNotContains(self.client.get('/netcontrol/discovery/'), 'impressora-02')
        self.assertContains(self.client.get('/netcontrol/discovery/?ignored=1'), 'impressora-02')

    def test_scope_and_known_devices(self):
        self.client.force_login(user('outro', 'SC', is_staff=True))
        self.assertNotContains(self.client.get('/netcontrol/discovery/'), 'impressora-02')
        self.assertEqual(self.client.post('/netcontrol/discovery/', {'host': DiscoveredHost.objects.first().pk}).status_code, 404)
        self.client.force_login(user('consulta', 'PDU'))
        self.assertEqual(self.client.get('/netcontrol/discovery/').status_code, 302)
        asset('Xerox', kind='printer', ip='192.168.30.92')
        self.client.force_login(user('mais', 'PDU', is_staff=True))
        self.assertNotContains(self.client.get('/netcontrol/discovery/'), 'impressora-02')


class AppModeTests(TestCase):
    def test_only_network_menu_inside_the_app(self):
        self.client.force_login(user('operador', 'PDU', is_staff=True))
        page = self.client.get('/netcontrol/', **APP)
        self.assertContains(page, 'app-tabs')
        self.assertNotContains(page, 'Calendário de fluxo')
        page = self.client.get('/netcontrol/')
        self.assertNotContains(page, 'app-tabs')
        self.assertContains(page, 'Calendário de fluxo')
        self.assertEqual(self.client.get('/netcontrol/app/').status_code, 200)
