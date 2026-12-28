from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from flow.models import AuditLog

from .links import describe
from .models import Interface, NetworkLink
from .testing import asset, user


def port(device, index, **fields):
    return Interface.objects.create(asset=device, index=index, name=f'porta {index}', **{'status': 'online', 'speed_bps': 1_000_000_000, **fields})


class LinkTests(TestCase):
    def setUp(self):
        now = timezone.now()
        live = {'last_status': 'online', 'last_checked': now}
        self.router = asset('Roteador', kind='router', ip='192.168.0.254', **live)
        self.switch = asset('Switch', **live)
        self.other = asset('Alheio', code='SC', ip='192.168.0.9', **live)
        self.r1, self.r2 = port(self.router, 1, rx_bps=100_000_000, tx_bps=500_000_000), port(self.router, 2)
        self.s1, self.s2 = port(self.switch, 1), port(self.switch, 2)
        self.o1 = port(self.other, 1)
        self.client.force_login(user('operador', 'PDU', is_staff=True))

    def post(self, url='/netcontrol/links/new/', **data):
        values = {'source': self.router.pk, 'source_interface': self.r1.pk, 'target': self.switch.pk, 'target_interface': self.s1.pk, 'evidence': 'manual', 'notes': ''}
        return self.client.post(url, {**values, **data})

    def link(self, **fields):
        return NetworkLink.objects.create(**{'source': self.router, 'source_interface': self.r1, 'target': self.switch, 'target_interface': self.s1, **fields})

    def test_create_edit_and_delete_are_audited(self):
        self.assertRedirects(self.post(), '/netcontrol/links/')
        link = NetworkLink.objects.get()
        self.assertRedirects(self.post(f'/netcontrol/links/{link.pk}/edit/', target_interface=self.s2.pk), '/netcontrol/links/')
        link.refresh_from_db()
        self.assertEqual(link.target_interface, self.s2)
        self.assertEqual(self.client.get(f'/netcontrol/links/{link.pk}/delete/').status_code, 405)
        self.client.post(f'/netcontrol/links/{link.pk}/delete/')
        self.assertFalse(NetworkLink.objects.exists())
        self.assertEqual(set(AuditLog.objects.filter(object_type='NetworkLink').values_list('action', flat=True)), {'create', 'update', 'delete'})

    def test_rejects_invalid_ends(self):
        for data in ({'target': self.router.pk, 'target_interface': ''}, {'target_interface': self.r2.pk}, {'target': self.other.pk, 'target_interface': self.o1.pk}):
            self.assertEqual(self.post(**data).status_code, 400, data)
        self.assertFalse(NetworkLink.objects.exists())

    def test_rejects_used_port_and_repeated_pair_in_any_direction(self):
        self.link()
        reverse = {'source': self.switch.pk, 'target': self.router.pk}
        self.assertContains(self.post(target_interface=self.s2.pk), 'já está em outra conexão', status_code=400)
        self.assertContains(self.post(**reverse, source_interface='', target_interface=''), 'Já existe uma conexão', status_code=400)
        self.assertEqual(self.post(**reverse, source_interface=self.s2.pk, target_interface=self.r2.pk).status_code, 302)

    def test_old_record_without_ports_can_be_completed(self):
        link = self.link(source_interface=None, target_interface=None)
        self.assertContains(self.client.get('/netcontrol/links/'), 'Informe as portas')
        self.assertEqual(self.post().status_code, 400)
        self.assertEqual(self.post(f'/netcontrol/links/{link.pk}/edit/').status_code, 302)

    def test_state_speed_and_traffic(self):
        link, now = self.link(), timezone.now()
        row = describe(link, now)
        self.assertEqual((row['state'], row['speed'], row['rx'], row['usage'], row['mismatch']), ('up', 1_000_000_000, 100_000_000, 50, False))
        link.source_interface = None
        self.s1.rx_bps, self.s1.tx_bps, link.target_interface = 7, 9, self.s1
        self.assertEqual((describe(link, now)['rx'], describe(link, now)['tx']), (9, 7))
        link.source_interface = self.r1
        self.s1.speed_bps = 100_000_000
        self.assertTrue(describe(link, now)['mismatch'])
        self.s1.status = 'offline'
        self.assertEqual(describe(link, now)['state'], 'down')
        self.switch.last_status, link.target = 'offline', self.switch
        self.assertEqual(describe(link, now)['state'], 'offline')
        self.assertEqual(describe(link, now + timedelta(hours=1))['state'], 'stale')

    def test_scope(self):
        hidden = self.link(target=self.other, target_interface=self.o1)
        self.assertNotContains(self.client.get('/netcontrol/links/'), 'Alheio')
        self.assertEqual(self.client.get(f'/netcontrol/links/{hidden.pk}/edit/').status_code, 404)
        self.assertEqual(self.client.post(f'/netcontrol/links/{hidden.pk}/delete/').status_code, 404)
        self.assertNotContains(self.client.get('/netcontrol/links/new/'), 'Alheio')
        self.assertNotContains(self.client.get(f'/netcontrol/devices/{self.router.pk}/'), 'Alheio')
        self.client.force_login(user('consulta', 'PDU'))
        self.assertEqual(self.client.get('/netcontrol/links/').status_code, 302)
        self.assertEqual(self.post().status_code, 302)
        self.assertEqual(NetworkLink.objects.count(), 1)

    def test_topology_and_device_page_show_both_ends(self):
        self.link()
        item = self.client.get('/netcontrol/topology.json').json()['links'][0]
        self.assertEqual((item['source_interface__name'], item['target_interface__name'], item['state']), ('porta 1', 'porta 1', 'up'))
        self.assertContains(self.client.get(f'/netcontrol/devices/{self.switch.pk}/'), 'Ligada a')

    def test_company_filter_keeps_cross_company_link_out_of_loose_list(self):
        self.link(target=self.other, target_interface=self.o1)
        self.client.force_login(user('chefe', is_staff=True, is_superuser=True))
        response = self.client.get('/netcontrol/links/?company=PDU')
        self.assertEqual([a.name for a in response.context['loose']], ['Switch'])

    def test_admin_addresses_open_the_new_page(self):
        link = self.link()
        self.client.force_login(user('chefe', is_staff=True, is_superuser=True))
        base = '/admin/netcontrol/networklink/'
        self.assertRedirects(self.client.get(base), '/netcontrol/links/')
        self.assertRedirects(self.client.get(base + 'add/'), '/netcontrol/links/new/')
        self.assertRedirects(self.client.get(f'{base}{link.pk}/change/'), f'/netcontrol/links/{link.pk}/edit/')
