"""Porta de origem dos aparelhos, busca imediata e cores dos suprimentos."""
from datetime import timedelta
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from .collector import CentralCollector, pending, reader
from .discovery import origins
from .models import DiscoveredHost, Interface, MacTable, NetworkAsset, NetworkLink
from .printers import tone
from .snmp_fake import FakeDevice
from .testing import asset, user
from .test_peripherals import PING, store

XEROX, PC, AP = '9C:93:4E:00:00:01', '00:1B:21:00:00:04', '24:5A:4C:00:00:03'
PORTS = [{'index': i, 'name': f'port {i}: Gigabit', 'status': 'online', 'physical': True, 'mac': '', 'speed_bps': None, 'rx': 1, 'tx': 1, 'err': 0, 'crc': 0} for i in (12, 24)]


class ParserTests(SimpleTestCase):
    def test_mac_table_with_and_without_vlan(self):
        rows = {(30, 156, 147, 78, 0, 0, 1): 5, (156, 147, 78, 0, 0, 2): 6, (1, 2): 3, (1, 0, 0, 0, 0, 0, 1): 0}
        self.assertEqual(reader.parse_mac_table(rows, {(5,): 12}), {XEROX: 12, '9C:93:4E:00:00:02': 6})

    def test_supply_colours(self):
        names = (('Cyan Toner', ''), ('Toner', 'magenta'), ('Toner preto', ''), ('Waste', ''), ('Cyan/Black', ''))
        self.assertEqual([tone({'name': n, 'color': c}) for n, c in names], ['cyan', 'magenta', 'black', '', ''])


class RealLibraryTests(SimpleTestCase):
    def device(self, kind, tree):
        fake = FakeDevice({'1.3.6.1.2.1.1.1.0': b'Teste', '1.3.6.1.2.1.1.3.0': 12345, '1.3.6.1.2.1.2.2.1.2.12': b'port 12', **tree})
        self.addCleanup(fake.socket.close)
        return {'id': 1, 'kind': kind, 'ip': '127.0.0.1', 'port': fake.port, 'protocol': 'snmp', 'credentials': {'community': 'leitura'}}

    def test_switch_and_its_mac_table(self):
        device = self.device('switch', {'1.3.6.1.2.1.17.1.4.1.2.5': 12, **{f'1.3.6.1.2.1.17.7.1.2.2.1.2.30.156.147.78.0.0.{n}': 5 for n in range(1, 61)}})
        self.assertEqual(reader.collect_snmp(device)['ports'][0]['name'], 'port 12')
        table = reader.collect_mac_table(device)
        self.assertEqual((len(table), table[XEROX]), (60, 12))

    def test_printer(self):
        base = '1.3.6.1.2.1.43.'
        data = reader.collect_snmp(self.device('printer', {base + '10.2.1.4.1.1': 579383, base + '11.1.1.6.1.1': b'Cyan Toner', base + '11.1.1.8.1.1': 200, base + '11.1.1.9.1.1': 50}))
        self.assertEqual((data['printer']['pages'], data['printer']['supplies'][0]['percent']), (579383, 25))


class OriginTests(TestCase):
    def setUp(self):
        self.router = asset('MikroTik', kind='router', protocol='ros_api', username='g', ip='192.168.30.1', collection_mode='central', secret={'password': 'x'})
        self.switch = asset('SG 2404', collection_mode='central', ip='192.168.0.3', secret={'community': 'leitura-secreta'})
        self.client.force_login(user('operador', 'PDU', is_staff=True))

    def collect(self, table):
        system = {'uptime_seconds': 5}
        hosts = [{'mac': XEROX, 'ip': '192.168.30.50', 'name': 'IMP-RH', 'interface': 'vlan30-adm', 'platform': ''}, {'mac': PC, 'ip': '192.168.30.60', 'name': 'PC', 'interface': '', 'platform': ''}]
        effect = {'side_effect': table} if isinstance(table, Exception) else {'return_value': table}
        with patch.object(reader, 'ping', return_value=PING), patch.object(reader, 'collect_snmp', return_value={'system': system, 'ports': PORTS}), \
                patch.object(reader, 'collect_routeros', return_value={'system': system, 'ports': [], 'hosts': hosts, 'macs': {XEROX: 'ether2', PC: 'ether2', AP: 'ether2'}}), \
                patch.object(reader, 'collect_mac_table', **effect) as read:
            self.collector = getattr(self, 'collector', None) or CentralCollector()
            self.collector.collect(pending())
        return read

    def test_origin_reaches_the_pages(self):
        self.collect({XEROX: 12, PC: 24, AP: 24})
        page = self.client.get('/netcontrol/discovery/')
        self.assertContains(page, 'IMP-RH')
        self.assertContains(page, '<strong>port 12</strong>')
        self.assertContains(page, 'mais 1 na mesma porta')
        printer = asset('Impressora RH', kind='printer', ip='192.168.30.50')
        self.assertContains(self.client.get(f'/netcontrol/devices/{printer.pk}/'), '<strong>port 12</strong>')
        self.client.force_login(user('alheio', 'SC', is_staff=True))
        self.assertNotContains(self.client.get('/netcontrol/discovery/'), 'port 12')

    def test_registered_uplinks_and_old_tables_are_ignored(self):
        self.collect({XEROX: 12, PC: 24, AP: 24})
        uplink = Interface.objects.get(asset=self.switch, index=24)
        NetworkLink.objects.create(source=self.router, target=self.switch, target_interface=uplink)
        found = origins(NetworkAsset.objects.all())
        self.assertEqual((found[XEROX]['port'], found[PC]['device']), ('port 12: Gigabit', self.router))
        MacTable.objects.update(read_at=timezone.now() - timedelta(hours=2))
        self.assertEqual(origins(NetworkAsset.objects.all()), {})

    def test_search_button_reads_at_once_and_ends(self):
        self.collect({XEROX: 12})
        self.assertEqual(pending(), [])
        self.assertFalse(self.collect({}).called)
        self.client.post('/netcontrol/discovery/', {'search': '1'})
        self.assertContains(self.client.get('/netcontrol/discovery/'), 'Buscando…')
        self.assertEqual(len(pending()), 2)
        self.assertTrue(self.collect({XEROX: 24}).called)
        self.assertNotContains(self.client.get('/netcontrol/discovery/'), 'Buscando…')
        self.assertEqual(origins(NetworkAsset.objects.all())[XEROX]['port'], 'port 24: Gigabit')

    def test_unreadable_table_does_not_break_the_monitoring(self):
        self.client.post('/netcontrol/discovery/', {'search': '1'})
        with self.assertLogs('agent', 'WARNING'):
            self.collect(reader.AgentError('SNMP não respondeu'))
        self.switch.refresh_from_db()
        self.assertEqual((self.switch.last_status, MacTable.objects.filter(requested_at__isnull=False).count()), ('online', 0))
        self.assertEqual(origins(NetworkAsset.objects.all())[XEROX]['port'], 'ether2')

    def test_readers_cannot_search(self):
        self.client.force_login(user('leitor', 'PDU'))
        self.assertEqual(self.client.post('/netcontrol/discovery/', {'search': '1'}).status_code, 302)
        self.assertFalse(MacTable.objects.exists())
        self.assertNotContains(self.client.get('/netcontrol/'), 'Buscar na rede')

    def test_hostile_table_is_safe(self):
        store(self.switch, macs=[{'mac': XEROX, 'port': '<b>1'}, {'mac': 'x', 'port': '2'}])
        DiscoveredHost.objects.create(asset=self.router, mac=XEROX, ip='192.168.30.50', first_seen=timezone.now(), last_seen=timezone.now())
        self.assertEqual(MacTable.objects.get().macs, {XEROX: '<b>1'})
        self.assertContains(self.client.get('/netcontrol/discovery/'), '&lt;b&gt;1')
