"""Aparelhos que ignoram ping, acompanhados pelo que o MikroTik vê."""
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase

from .collector import CentralCollector, reader
from .models import NetworkIncident
from .test_agent import HAS_ROUTEROS, FakeRouter
from .testing import asset, company, user

MAC, OTHER = 'D8:77:8B:00:00:01', '40:ED:00:00:00:02'
SILENT = {'icmp': False, 'packet_loss': 100.0, 'latency_ms': None}
PING = {'icmp': True, 'packet_loss': 0.0, 'latency_ms': 1.0}


class ParserTests(SimpleTestCase):
    def test_who_is_talking(self):
        see = lambda bridge, arp: reader.parse_present([MAC], bridge, arp)[MAC]
        self.assertTrue(see([{'mac-address': MAC.lower()}], []))
        self.assertFalse(see([{'mac-address': MAC, 'local': 'true'}], []))
        self.assertTrue(see([], [{'mac-address': MAC, 'status': 'reachable'}]))
        for row in ({'status': 'stale'}, {'status': 'failed'}, {'complete': 'true', 'dynamic': 'true'}):
            self.assertFalse(see([], [{'mac-address': MAC, **row}]))
        self.assertTrue(see(None, [{'mac-address': MAC, 'complete': 'true', 'dynamic': 'true'}]))
        self.assertFalse(see(None, [{'mac-address': MAC, 'complete': 'true', 'dynamic': 'false'}]))

    def test_real_library(self):
        if not HAS_ROUTEROS:
            self.skipTest('librouteros não instalado')
        router = FakeRouter()
        self.addCleanup(router.listener.close)
        router.ANSWERS = {**router.ANSWERS, '/interface/bridge/host/print': [{'mac-address': MAC, 'on-interface': 'ether3'}]}
        data = reader.collect_routeros({'ip': '127.0.0.1', 'port': router.port, 'username': 'm', 'credentials': {'password': 'senha-api'}, 'watch': [MAC, OTHER], 'discover': True}, None)
        self.assertEqual((data['present'], data['macs']), ([{'mac': MAC, 'seen': True}, {'mac': OTHER, 'seen': False}], {MAC: 'ether3'}))


class PresenceTests(TestCase):
    def setUp(self):
        self.router = asset('MikroTik', kind='router', protocol='ros_api', username='g', ip='192.168.30.1', collection_mode='central', secret={'password': 'x'})
        self.quiet = asset('Roteador da sala', kind='router', protocol='presence', ip='10.0.1.62', mac=MAC.replace(':', '-').lower(), collection_mode='central')
        self.collector = CentralCollector()

    def poll(self, seen=None, answers=False):
        """O roteador é lido antes; o aparelho usa essa leitura na rodada seguinte."""
        def routeros(device, last):
            self.assertEqual(device['watch'], [MAC])
            return {'system': {}, 'ports': [], **({} if seen is None else {'present': [{'mac': MAC, 'seen': seen}]})}
        def ping(ip, count):
            return PING if answers or ip == self.router.ip else SILENT
        with patch.object(reader, 'ping', side_effect=ping), patch.object(reader, 'collect_routeros', side_effect=routeros):
            self.collector.collect([self.router])
            self.collector.collect([self.quiet])
        self.quiet.refresh_from_db()
        return self.quiet.last_status

    def test_silent_but_present_is_online(self):
        self.assertEqual(self.poll(True), 'online')
        self.assertEqual((self.quiet.last_error, self.quiet.snapshot['packet_loss'], NetworkIncident.objects.exists()), ('', None, False))
        self.client.force_login(user('leitor', 'PDU'))
        self.assertContains(self.client.get(f'/netcontrol/devices/{self.quiet.pk}/'), 'Na rede')

    def test_absent_is_offline_and_returns(self):
        self.poll(True)
        self.assertEqual(self.poll(False), 'offline')
        self.assertIn('não aparece no MikroTik', NetworkIncident.objects.get().detail)
        self.assertEqual(self.poll(True), 'online')
        self.assertIsNotNone(NetworkIncident.objects.get().resolved_at)

    def test_unknown_is_not_an_outage(self):
        self.assertEqual(self.poll(None), 'error')
        self.assertFalse(NetworkIncident.objects.exists())
        self.poll(True)
        with patch.object(reader, 'ping', return_value=SILENT), patch.object(reader, 'collect_routeros', side_effect=reader.AgentError('sem acesso')):
            self.collector.collect([self.router])
            self.collector.collect([self.quiet])
        self.quiet.refresh_from_db()
        self.assertEqual(self.quiet.last_status, 'error')
        self.assertFalse(NetworkIncident.objects.filter(asset=self.quiet).exists())

    def test_ping_still_counts(self):
        self.assertEqual(self.poll(False, answers=True), 'online')

    def test_form_requires_mac(self):
        self.client.force_login(user('operador', 'PDU', is_staff=True))
        data = {'name': 'Sala', 'kind': 'router', 'company': company('PDU').pk, 'criticality': 'normal', 'ip': '10.0.1.63', 'protocol': 'presence',
                'collection_mode': 'central', 'expected_interval': 60, 'latency_alert_ms': 100, 'sla_target': '99.5', 'enabled': 'on'}
        for bad in ({}, {'mac': 'abc'}, {'mac': OTHER, 'collection_mode': 'agent'}):
            self.assertEqual(self.client.post('/netcontrol/devices/new/', {**data, **bad}).status_code, 400)
        self.assertEqual(self.client.post('/netcontrol/devices/new/', {**data, 'mac': OTHER}).status_code, 302)
