"""Conexões criadas sozinhas a partir das tabelas de MAC."""
from django.test import TestCase
from django.utils import timezone

from .autolink import sync
from .models import DiscoveredHost, Interface, MacTable, NetworkLink
from .testing import asset, user

XEROX, AP, PHONE, PC = '9C:93:4E:00:00:01', '24:5A:4C:00:00:03', '10:00:00:00:00:01', '10:00:00:00:00:02'


class AutoLinkTests(TestCase):
    def setUp(self):
        self.staff = user('operador', 'SC', is_staff=True)
        self.client.force_login(self.staff)
        self.router = asset('MikroTik', 'SC', kind='router', protocol='ros_api', ip='192.168.30.1')
        self.switch = asset('Switch Doca', 'SC', kind='switch', ip='192.168.0.2')
        self.xerox = asset('Phaser', 'SC', kind='printer', ip='192.168.30.92')
        self.ap = asset('AP Guichê', 'SC', kind='ap', ip='192.168.32.26', mac=AP)
        self.ports = {(d.pk, n): Interface.objects.create(asset=d, index=i, name=n, status='online')
                      for d, n, i in ((self.router, 'ether2', 2), (self.switch, 'port 5', 5), (self.switch, 'port 6', 6), (self.switch, 'port 7', 7))}
        now = timezone.now()
        DiscoveredHost.objects.create(asset=self.router, mac=XEROX, ip='192.168.30.92', first_seen=now, last_seen=now)
        self.table(self.router, {XEROX: 'ether2', AP: 'ether2', PHONE: 'ether2', PC: 'ether2'})
        self.table(self.switch, {XEROX: 'port 5', AP: 'port 6', PHONE: 'port 6'})

    def table(self, device, macs):
        MacTable.objects.update_or_create(asset=device, defaults={'macs': macs, 'read_at': timezone.now()})

    def link(self, item):
        found = NetworkLink.objects.get(target=item)
        return found.source, found.source_interface.name, found.evidence, found.automatic

    def test_creates_once_and_follows_the_device(self):
        sync()
        sync()
        self.assertEqual(NetworkLink.objects.count(), 2)
        self.assertEqual(self.link(self.xerox), (self.switch, 'port 5', 'detected', True))
        # The phone on the same port is a client of the access point.
        self.assertEqual(self.link(self.ap), (self.switch, 'port 6', 'detected', True))
        self.table(self.switch, {XEROX: 'port 7', AP: 'port 6'})
        sync()
        self.assertEqual(self.link(self.xerox)[1], 'port 7')
        self.table(self.switch, {})
        self.table(self.router, {})
        sync()
        self.assertEqual(self.link(self.xerox)[1], 'port 7')
        self.assertContains(self.client.get('/netcontrol/links/'), 'Detectada automaticamente')

    def test_shared_port_is_only_supposed(self):
        self.table(self.switch, {XEROX: 'port 5', PC: 'port 5', PHONE: 'port 5'})
        sync()
        self.assertEqual(self.link(self.xerox), (self.switch, 'port 5', 'inferred', True))
        self.assertEqual(self.link(self.ap), (self.router, 'ether2', 'detected', True))

    def test_manual_record_wins(self):
        sync()
        port = self.ports[self.switch.pk, 'port 5']
        # The port held by a detected link stays free for a person to use.
        response = self.client.post('/netcontrol/links/new/', {'source': self.switch.pk, 'source_interface': port.pk, 'target': self.xerox.pk, 'evidence': 'manual'})
        self.assertEqual(response.status_code, 302)
        sync()
        self.assertEqual(self.link(self.xerox), (self.switch, 'port 5', 'manual', False))

    def test_removed_link_does_not_come_back(self):
        sync()
        self.client.post(f'/netcontrol/links/{NetworkLink.objects.get(target=self.xerox).pk}/delete/')
        sync()
        self.xerox.refresh_from_db()
        self.assertEqual((NetworkLink.objects.filter(target=self.xerox).exists(), self.xerox.auto_link), (False, False))

    def test_editing_makes_it_manual(self):
        sync()
        found = NetworkLink.objects.get(target=self.xerox)
        self.client.post(f'/netcontrol/links/{found.pk}/edit/', {'source': self.switch.pk, 'source_interface': found.source_interface_id, 'target': self.xerox.pk, 'evidence': 'manual', 'notes': 'patch 12'})
        self.table(self.switch, {XEROX: 'port 7'})
        sync()
        self.assertEqual(self.link(self.xerox), (self.switch, 'port 5', 'manual', False))

    def test_uplink_does_not_block_other_devices(self):
        NetworkLink.objects.create(source=self.router, source_interface=self.ports[self.router.pk, 'ether2'], target=self.switch)
        sync()
        self.assertEqual(self.link(self.xerox)[:2], (self.switch, 'port 5'))

    def test_list_shows_the_port(self):
        page = self.client.get('/netcontrol/devices/')
        self.assertContains(page, 'Switch Doca')
        self.assertContains(page, 'Porta de origem')
        self.assertContains(page, '<strong>port 5</strong>', html=True)
