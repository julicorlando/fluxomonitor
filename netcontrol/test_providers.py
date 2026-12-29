"""Provedores de internet: estado pelo MikroTik, quedas, avisos e telas."""
from datetime import timedelta

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from flow.models import AuditLog, NotificationConfig, SystemNotice

from .ingest import clean_sample, record_sample
from .models import NetworkIncident, Provider
from .test_agent import HAS_ROUTEROS, FakeRouter, local
from .testing import asset, port, sample, user

DTEL, NAZA = '138.0.0.220', '177.0.0.242'
ADDRESSES = [{'address': f'{DTEL}/32', 'network': '100.64.0.1', 'interface': 'pppoe-dtel', 'dynamic': 'true'},
             {'address': f'{NAZA}/32', 'network': '100.65.0.1', 'interface': 'pppoe-nazanet'},
             {'address': '192.168.30.1/24', 'network': '192.168.30.0', 'interface': 'vlan30-adm'}, {'address': '10.9.9.9/24', 'interface': 'x', 'disabled': 'true'}]
IFACES = [{'name': 'pppoe-dtel', 'running': 'true'}, {'name': 'pppoe-nazanet', 'running': 'false'}, {'name': 'vlan30-adm', 'running': 'true'}]


class WanTests(SimpleTestCase):
    def test_addresses_and_active_route(self):
        for route in ({'gateway': 'pppoe-dtel'}, {'gateway': '100.64.0.1', 'immediate-gw': '100.64.0.1%pppoe-dtel'},
                      {'gateway': '100.64.0.1', 'gateway-status': '100.64.0.1 reachable via  pppoe-dtel'}):
            wan = local.parse_wan(ADDRESSES, [{**route, 'active': 'true'}, {'gateway': 'pppoe-nazanet', 'active': 'false'}], IFACES)
            self.assertEqual([(w['ip'], w['up'], w['active']) for w in wan], [(DTEL, True, True), (NAZA, False, False), ('192.168.30.1', True, False)])
        self.assertFalse(local.parse_wan(ADDRESSES, None, IFACES)[0]['active'])

    def test_real_library(self):
        if not HAS_ROUTEROS:
            self.skipTest('librouteros não instalado')
        router = FakeRouter()
        self.addCleanup(router.listener.close)
        router.ANSWERS = {**router.ANSWERS, '/ip/address/print': [{'address': f'{DTEL}/32', 'interface': 'ether1-WAN'}], '/ip/route/print': [{'gateway': 'ether1-WAN', 'active': 'true'}]}
        data = local.collect_routeros({'ip': '127.0.0.1', 'port': router.port, 'username': 'm', 'credentials': {'password': 'senha-api'}}, None)
        self.assertEqual(data['wan'], [{'ip': DTEL, 'remote': '', 'interface': 'ether1-WAN', 'up': True, 'active': True}])


class ProviderTests(TestCase):
    def setUp(self):
        self.router = asset('MikroTik', kind='router', protocol='ros_api', ip='192.168.30.1')
        self.client.force_login(user('operador', 'PDU', is_staff=True))
        NotificationConfig.objects.create(pk=1, enabled=True, recipient='5581999999999', activated_at=timezone.now() - timedelta(days=1))
        self.start = timezone.now() - timedelta(minutes=20)

    def collect(self, minute, *up, wan=None, **extra):
        rows = [{'ip': ip, 'remote': '', 'interface': name, 'up': True, 'active': True} for ip, name in ((DTEL, 'ether1'), (NAZA, 'ether2')) if ip in up]
        at = self.start + timedelta(minutes=minute)
        raw = sample(self.router, at, checks={'management': True}, interfaces=[port(1, rx_bps=1000, tx_bps=2000), port(2)], wan=rows if wan is None else wan, **extra)
        record_sample(self.router.pk, clean_sample(raw, at), 'x', now=at)
        self.router.refresh_from_db()

    def add(self, name='DTEL', ip=DTEL, **data):
        return self.client.post('/netcontrol/providers/new/', {'name': name, 'ip': ip, 'router': self.router.pk, 'support': '0800 123', **data})

    def states(self):
        return {p.name: p.state for p in Provider.objects.all()}

    def test_drop_warns_on_the_second_reading_and_resolves(self):
        self.assertEqual(self.add().status_code, 302)
        self.add('Nazanet', NAZA)
        self.collect(0, DTEL, NAZA)
        self.assertEqual(self.states(), {'DTEL': 'up', 'Nazanet': 'up'})
        self.collect(1, NAZA)
        incident = NetworkIncident.objects.get()
        self.assertEqual((incident.kind, incident.interface.name, SystemNotice.objects.count()), ('provider', 'ether1', 0))
        self.collect(2)
        self.collect(3)
        self.assertEqual(NetworkIncident.objects.filter(resolved_at__isnull=True).count(), 2)
        notices = ' '.join(f'{n.title} {n.reason}' if hasattr(n, 'reason') else str(n.__dict__) for n in SystemNotice.objects.all())
        self.assertEqual(SystemNotice.objects.count(), 2)
        for text in ('Provedor de internet fora', 'DTEL', 'Nazanet', '0800 123'):
            self.assertIn(text, notices)
        self.collect(4, DTEL, NAZA)
        self.assertFalse(NetworkIncident.objects.filter(resolved_at__isnull=True).exists())
        self.assertEqual(self.states(), {'DTEL': 'up', 'Nazanet': 'up'})

    def test_interface_without_link_is_a_drop(self):
        self.add()
        self.collect(0, wan=[{'ip': DTEL, 'remote': '', 'interface': 'ether1', 'up': False, 'active': False}])
        self.assertEqual((self.states()['DTEL'], NetworkIncident.objects.count()), ('down', 1))

    def test_wrong_ip_is_not_an_outage(self):
        self.add(ip='203.0.113.9')
        self.collect(0, DTEL)
        self.collect(1, DTEL)
        self.assertEqual((self.states()['DTEL'], NetworkIncident.objects.exists()), ('missing', False))

    def test_changing_the_ip_ends_the_old_outage(self):
        self.add()
        self.collect(0, DTEL)
        self.collect(1)
        provider = Provider.objects.get()
        self.client.post(f'/netcontrol/providers/{provider.pk}/edit/', {'name': 'DTEL', 'ip': NAZA, 'router': self.router.pk})
        self.assertFalse(NetworkIncident.objects.filter(resolved_at__isnull=True).exists())
        self.collect(2, NAZA)
        self.assertEqual(self.states()['DTEL'], 'up')

    def test_failed_address_reading_keeps_the_state(self):
        self.add()
        self.collect(0, DTEL)
        at = self.start + timedelta(minutes=1)
        raw = sample(self.router, at, checks={'management': False})
        record_sample(self.router.pk, clean_sample(raw, at), 'y', now=at)
        self.assertEqual((self.states()['DTEL'], NetworkIncident.objects.exists()), ('up', False))

    def test_pages_and_panel(self):
        self.start = timezone.now()
        self.collect(0, DTEL)
        page = self.client.get('/netcontrol/providers/new/')
        self.assertContains(page, DTEL)
        self.add(name='<b>DTEL')
        self.collect(0.01, DTEL)
        row = self.client.get('/api/v1/netcontrol/status/').json()['providers'][0]
        self.assertEqual((row['state'], row['active'], row['port'], row['rx_bps']), ('up', True, 'ether1', 1000))
        page = self.client.get('/netcontrol/providers/')
        self.assertContains(page, '&lt;b&gt;DTEL')
        self.assertContains(page, 'Saída de internet em uso')
        self.assertContains(self.client.get('/netcontrol/'), 'net-providers')
        self.collect(0.02)
        self.assertContains(self.client.get('/netcontrol/providers/'), 'Ainda fora')

    def test_validation_and_access(self):
        self.assertEqual(self.add(ip='abc').status_code, 400)
        self.add()
        self.assertEqual(self.add().status_code, 400)
        switch = asset('Switch', ip='192.168.0.9')
        self.assertEqual(self.add(ip=NAZA, router=switch.pk).status_code, 400)
        pk = Provider.objects.get().pk
        self.client.force_login(user('alheio', 'SC', is_staff=True))
        self.assertNotContains(self.client.get('/netcontrol/providers/'), DTEL)
        self.assertEqual(self.client.get(f'/netcontrol/providers/{pk}/edit/').status_code, 404)
        self.assertEqual(self.client.post(f'/netcontrol/providers/{pk}/delete/').status_code, 404)
        self.assertEqual(self.client.get('/api/v1/netcontrol/status/').json()['providers'], [])
        self.client.force_login(user('leitor', 'PDU'))
        self.assertEqual(self.client.get('/netcontrol/providers/').status_code, 302)
        self.client.force_login(user('chefe', is_staff=True, is_superuser=True))
        self.client.post(f'/netcontrol/providers/{pk}/delete/')
        self.assertFalse(Provider.objects.exists())
        self.assertTrue(AuditLog.objects.filter(object_type='Provider', action='delete').exists())
