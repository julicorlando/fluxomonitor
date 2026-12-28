import socket
import threading
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase

from . import rdp
from .collector import CentralCollector, reader
from .models import NetworkAsset, NetworkIncident
from .testing import asset, company, user

SILENT = {'icmp': False, 'packet_loss': 100.0, 'latency_ms': None}
PING = {'icmp': True, 'packet_loss': 0.0, 'latency_ms': 180.0}
IP = '159.195.18.78'


class Server:
    """Uma conexão que responde com os bytes informados."""
    def __init__(self, answer):
        self.socket, self.received = socket.create_server(('127.0.0.1', 0)), b''
        self.port = self.socket.getsockname()[1]
        self.thread = threading.Thread(target=self.serve, args=(answer,), daemon=True)
        self.thread.start()

    def serve(self, answer):
        with self.socket, self.socket.accept()[0] as peer:
            self.received = peer.recv(64)
            peer.sendall(answer)


class HandshakeTests(SimpleTestCase):
    def test_handshake(self):
        server = Server(bytes.fromhex('030000130ed000001234000201080002000000'))
        ok, latency, error = rdp.check('127.0.0.1', server.port)
        server.thread.join(5)
        self.assertEqual((ok, error, server.received), (True, '', rdp.REQUEST))
        self.assertEqual((len(rdp.REQUEST), rdp.REQUEST[3]), (19, 19))
        self.assertIsNotNone(latency)

    def test_other_service_and_closed_port(self):
        for answer in (b'SSH-2.0-OpenSSH\r\n', b''):
            self.assertIn('não respondeu', rdp.check('127.0.0.1', Server(answer).port)[2])
        with socket.create_server(('127.0.0.1', 0)) as free:
            port = free.getsockname()[1]
        self.assertIn('recusada', rdp.check('127.0.0.1', port)[2])


class CloudServerTests(TestCase):
    def setUp(self):
        self.cloud = asset('Servidor RDC', kind='server', ip=IP, protocol='rdp', collection_mode='central', latency_alert_ms=0)

    def collect(self, result, ping=PING, internet=True, others=()):
        with patch.object(reader, 'ping', return_value=dict(ping)), patch.object(rdp, 'check', return_value=result), patch.object(rdp, 'internet', return_value=internet):
            CentralCollector().collect([self.cloud, *others])
        self.cloud.refresh_from_db()
        return self.cloud

    def test_online_even_when_ping_is_blocked(self):
        item = self.collect((True, 175.5, ''), SILENT)
        self.assertEqual((item.last_status, item.snapshot['latency_ms'], item.snapshot['packet_loss']), ('online', 175.5, None))

    def test_ping_without_rdp_is_offline_with_reason(self):
        self.assertEqual(self.collect((False, None, 'Conexão recusada na porta 3389')).last_status, 'offline')
        self.assertIn('recusada', NetworkIncident.objects.get(kind='offline').detail)
        self.collect((True, 170, ''))
        self.assertFalse(NetworkIncident.objects.filter(resolved_at__isnull=True).exists())

    def test_own_internet_outage_is_not_a_server_outage(self):
        self.assertEqual(self.collect((False, None, 'x'), SILENT, internet=False).last_status, 'error')
        self.assertFalse(NetworkIncident.objects.exists())

    def test_cloud_answer_does_not_hide_a_local_path_failure(self):
        local = [asset(f'S{i}', ip=f'192.168.0.{i}', protocol='http_icmp', collection_mode='central') for i in (1, 2)]
        self.collect((True, 170, ''), SILENT, others=local)
        self.assertEqual(set(NetworkAsset.objects.filter(pk__in=[a.pk for a in local]).values_list('last_status', flat=True)), {'error'})

    def test_pages(self):
        self.collect((True, 170, ''))
        self.client.force_login(user('consulta', 'PDU'))
        page = self.client.get(f'/netcontrol/devices/{self.cloud.pk}/')
        self.assertContains(page, 'Porta 3389')
        self.assertNotContains(page, 'Portas e interfaces')
        self.assertEqual(self.client.get('/api/v1/netcontrol/status/').json()['devices'][0]['protocol'], 'rdp')


class PublicAddressFormTests(TestCase):
    def post(self, **data):
        values = {'name': 'Nuvem', 'kind': 'server', 'company': company('PDU').pk, 'criticality': 'normal', 'ip': IP, 'protocol': 'rdp', 'port': '',
                  'collection_mode': 'central', 'expected_interval': 60, 'latency_alert_ms': 400, 'sla_target': '99.50', 'enabled': 'on'}
        return self.client.post('/netcontrol/devices/new/', {**values, **data})

    def test_rules(self):
        self.client.force_login(user('operador', 'PDU', is_staff=True))
        for data in ({'protocol': 'snmp', 'community': 'segredo'}, {'protocol': 'ros_api', 'username': 'a', 'password': 'b'}, {'collection_mode': 'agent'},
                     {'ip': '127.0.0.1'}, {'ip': '169.254.169.254'}, {'ip': '224.0.0.1'}, {'ip': '0.0.0.0'}):
            self.assertEqual(self.post(**data).status_code, 400, data)
        self.assertEqual(self.post().status_code, 302)
        self.assertEqual(NetworkAsset.objects.get().effective_port, 3389)
