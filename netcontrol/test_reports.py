import csv
import io
import random
from datetime import date, datetime, time, timedelta

from django.test import TestCase
from django.utils import timezone

from flow.models import ApiKey, AuditLog
from flow.services import ZONE

from .availability import percent, rebuild_hours
from .ingest import clean_sample, digest_of, finish_batch, record_sample
from .models import CollectorAgent, HourlyStat, Interface, NetworkAsset
from .reports import build, duration
from .testing import agent, asset, port, sample, user

DAY = date(2026, 12, 10)


def moment(hour, minute=0, day=DAY):
    return datetime.combine(day, time(hour, minute), ZONE)


class AvailabilityTests(TestCase):
    def setUp(self):
        self.asset = asset()
        self.now = moment(23)

    def feed(self, *points, item=None, **extra):
        item = item or self.asset
        stamps = []
        for at, up in points:
            raw = sample(item, at, icmp=up, **extra)
            record_sample(item.pk, clean_sample(raw, self.now), digest_of(raw), now=self.now)
            stamps.append(at)
        finish_batch({item.pk: stamps}, self.now)

    def minutes(self, start, end, down=()):
        return [(start + timedelta(minutes=i), i not in down) for i in range(int((end - start).total_seconds() // 60))]

    def report(self, assets=None, **kwargs):
        return build(assets or [self.asset], DAY, DAY, now=self.now, **kwargs)

    def test_ten_minutes_down_in_ten_hours(self):
        self.feed(*self.minutes(moment(8), moment(18), down=range(100, 110)))
        row = self.report()['rows'][0]
        self.assertEqual(row['down'], 600)
        # The final sample is worth the tolerance (3 min) instead of 1 min.
        self.assertEqual(row['up'], 36000 - 600 + 120)
        self.assertEqual(row['availability'], 98.33)
        self.assertFalse(row['met'])
        self.assertEqual((row['falls'], row['mttr'], row['longest']), (1, '10 min', '10 min'))
        data = self.report()
        self.assertEqual([h['hour'] for h in data['hours'] if h['falls']], [9])
        self.assertEqual(data['hours'][9]['down'], 600)

    def test_gap_without_collection_reduces_coverage_only(self):
        self.feed(*self.minutes(moment(8), moment(9)), *self.minutes(moment(11), moment(12)))
        self.now = moment(12)
        row = self.report()['rows'][0]
        self.assertEqual((row['availability'], row['down']), (100, 0))
        self.assertLess(row['coverage'], 60)
        self.assertEqual(len(self.report()['low_coverage']), 1)

    def test_order_of_arrival_does_not_change_the_result(self):
        points = self.minutes(moment(8), moment(12), down=(5, 6, 59, 60, 61, 130))
        self.feed(*points)
        expected = list(HourlyStat.objects.order_by('hour').values_list('hour', 'up_seconds', 'down_seconds', 'samples'))
        other = asset('Fora de ordem', ip='192.168.0.3')
        random.Random(7).shuffle(points)
        for start in range(0, len(points), 25):
            self.feed(*points[start:start + 25], item=other)
        self.assertEqual(expected, list(HourlyStat.objects.filter(asset=other).order_by('hour').values_list('hour', 'up_seconds', 'down_seconds', 'samples')))
        rebuild_hours(other, [p[0] for p in points], self.now)
        self.assertEqual(HourlyStat.objects.filter(asset=other).count(), len(expected))

    def test_outage_crossing_the_period_is_clipped(self):
        eve = DAY - timedelta(days=1)
        self.now = moment(1)
        self.feed(*self.minutes(moment(23, day=eve), moment(1), down=range(30, 90)))
        row = self.report()['rows'][0]
        self.assertEqual((row['down'], row['longest']), (1800, '30 min'))

    def test_inconclusive_samples_do_not_enter_the_sla(self):
        self.feed(*self.minutes(moment(8), moment(9)))
        self.feed((moment(9), False), checks={'icmp': None, 'management': False})
        row = self.report()['rows'][0]
        self.assertEqual((row['availability'], row['down'], row['falls']), (100, 0, 0))

    def test_total_is_weighted_and_empty_is_not_perfect(self):
        self.feed(*self.minutes(moment(8), moment(9), down=range(0, 60)))
        other = asset('B', ip='192.168.0.3')
        self.feed(*self.minutes(moment(8), moment(17)), item=other)
        idle = asset('Sem coleta', ip='192.168.0.4')
        data = self.report([self.asset, other, idle])
        self.assertEqual(data['measured'], 2)
        self.assertEqual(data['availability'], percent(sum(r['up'] for r in data['rows']), sum(r['down'] for r in data['rows'])))
        self.assertIsNone(data['rows'][-1]['availability'])
        self.assertIsNone(build([idle], DAY, DAY, now=self.now)['availability'])

    def test_percent_never_rounds_an_outage_to_full(self):
        self.assertEqual(percent(999999, 1), 99.99)
        self.assertIsNone(percent(0, 0))
        self.assertEqual((duration(0), duration(20), duration(5400), duration(90060)), ('0 min', '20 s', '1 h 30 min', '1 d 1 h 1 min'))

    def test_port_health_and_traffic_peaks(self):
        self.feed((moment(8), True), interfaces=[port(1, rx_bps=5_000_000, tx_bps=1_000, errors=3)])
        self.feed((moment(9), True), interfaces=[port(1, 'offline', rx_bps=0, crc_errors=2)])
        data = self.report()
        self.assertEqual((data['rows'][0]['rx'], data['rows'][0]['rx_at'].hour), ('5,0 Mbps', 8))
        self.assertEqual((data['ports'][0]['errors'], data['ports'][0]['crc'], data['ports'][0]['drops']), (3, 2, 1))


class ReportPageTests(TestCase):
    def setUp(self):
        self.asset = asset('=cmd|calc!A1', location='+55 rack')
        self.client.force_login(user('leitor', 'PDU'))
        now = timezone.now()
        raw = sample(self.asset, now - timedelta(minutes=1), icmp=False)
        record_sample(self.asset.pk, clean_sample(raw, now), digest_of(raw))
        finish_batch({self.asset.pk: [now - timedelta(minutes=1)]})

    def get(self, **params):
        return self.client.get('/netcontrol/reports/', params)

    def test_period_limit_matches_flow_reports(self):
        today = timezone.localdate()
        self.assertEqual(self.get(start=today - timedelta(days=92), end=today).status_code, 200)
        for params in ({'start': today - timedelta(days=93), 'end': today}, {'start': today, 'end': today - timedelta(days=1)},
                       {'end': today + timedelta(days=1)}, {'start': 'x'}, {'device': 'x'}):
            self.assertEqual(self.get(**params).status_code, 400, params)

    def test_csv_neutralizes_formulas_in_every_section(self):
        for section in ('', 'quedas', 'portas'):
            response = self.get(format='csv', section=section)
            self.assertIn('text/csv', response['Content-Type'])
            rows = list(csv.reader(io.StringIO(response.content.decode('utf-8-sig')), delimiter=';'))
            self.assertFalse([c for row in rows for c in row if c.startswith(('=', '+', '-', '@'))])
        rows = list(csv.reader(io.StringIO(self.get(format='csv').content.decode('utf-8-sig')), delimiter=';'))
        self.assertEqual((rows[1][0], rows[1][5], rows[1][6]), ("'=cmd|calc!A1", '0,0', '99,5'))

    def test_company_scope_applies_to_page_filters_and_csv(self):
        other = asset('Switch secreto', 'SC', ip='192.168.0.4')
        for params in ({}, {'company': 'SC'}, {'device': other.pk}, {'format': 'csv'}, {'format': 'csv', 'device': other.pk}):
            self.assertNotContains(self.get(**params), 'Switch secreto')


class PermissionTests(TestCase):
    def setUp(self):
        self.own, self.other, self.orphan = asset('Próprio'), asset('Alheio', 'SC', ip='192.168.0.2'), asset('Antigo', None, ip='192.168.0.3')
        self.reader = user('leitor', 'PDU')
        self.operator = user('operador', 'PDU', is_staff=True)
        self.admin = user('chefe', is_staff=True, is_superuser=True)

    def names(self):
        return {d['name'] for d in self.client.get('/api/v1/netcontrol/status/').json()['devices']}

    def test_anonymous_is_sent_to_login(self):
        for url in ('/netcontrol/', '/netcontrol/devices/', '/netcontrol/reports/', '/netcontrol/agents/', '/netcontrol/topology.json'):
            self.assertIn('/login/', self.client.get(url).url)
        self.assertEqual(self.client.get('/api/v1/netcontrol/status/').status_code, 401)

    def test_each_profile_sees_only_its_companies(self):
        for account in (self.reader, self.operator):
            self.client.force_login(account)
            self.assertEqual(self.names(), {'Próprio'})
            self.assertEqual([n['name'] for n in self.client.get('/netcontrol/topology.json').json()['nodes']], ['Próprio'])
            self.assertEqual(self.client.get(f'/netcontrol/devices/{self.other.pk}/').status_code, 404)
            self.assertEqual(self.client.get(f'/netcontrol/devices/{self.orphan.pk}/').status_code, 404)
            self.assertEqual(self.client.get('/netcontrol/agents/').status_code, 302)
            self.assertEqual(self.client.get('/admin/netcontrol/networkasset/').status_code, 302 if account is self.reader else 403)
        self.client.force_login(self.admin)
        self.assertEqual(self.names(), {'Próprio', 'Alheio', 'Antigo'})
        self.client.force_login(user('sem-empresa', is_staff=True))
        self.assertEqual(self.names(), set())
        self.assertContains(self.client.get('/netcontrol/'), 'Nenhum equipamento disponível')

    def test_reader_cannot_change_anything(self):
        self.client.force_login(self.reader)
        interface = Interface.objects.create(asset=self.own, index=1, name='ether1')
        self.assertEqual(self.client.get('/netcontrol/devices/').status_code, 302)
        for url in (f'/netcontrol/devices/{self.own.pk}/edit/', '/netcontrol/devices/new/', f'/netcontrol/devices/{self.own.pk}/ports/'):
            self.assertEqual(self.client.post(url, {'critical': interface.pk}).status_code, 302)
        interface.refresh_from_db()
        self.assertFalse(interface.critical)
        self.assertNotContains(self.client.get('/netcontrol/'), 'Adicionar equipamento')

    def test_operator_is_limited_to_own_company(self):
        self.client.force_login(self.operator)
        self.assertEqual(self.client.get(f'/netcontrol/devices/{self.other.pk}/edit/').status_code, 404)
        foreign = Interface.objects.create(asset=self.other, index=1, name='ether1')
        self.assertEqual(self.client.post(f'/netcontrol/devices/{self.other.pk}/ports/', {'critical': foreign.pk}).status_code, 404)
        self.client.post(f'/netcontrol/devices/{self.own.pk}/ports/', {'critical': foreign.pk})
        foreign.refresh_from_db()
        self.assertFalse(foreign.critical)
        response = self.client.post('/netcontrol/devices/new/', {'name': 'Invasor', 'kind': 'switch', 'company': self.other.company_id, 'ip': '192.168.0.9',
            'collection_mode': 'agent', 'protocol': 'http_icmp', 'criticality': 'low', 'expected_interval': 60, 'latency_alert_ms': 0, 'sla_target': 99})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(NetworkAsset.objects.filter(name='Invasor').exists())

    def test_agent_token_is_shown_once_and_can_be_revoked(self):
        self.client.force_login(self.admin)
        response = self.client.post('/netcontrol/agents/', {'name': 'PC da rede', 'companies': [self.own.company_id], 'can_ingest': 'on', 'deliver_credentials': 'on'})
        token = response.context['token']
        self.assertContains(response, token)
        self.assertNotContains(self.client.get('/netcontrol/agents/'), token)
        self.assertContains(self.client.get('/tokens/'), 'somente NetControl')
        self.assertNotIn(token, str(list(AuditLog.objects.values())))
        self.client.logout()
        headers = {'Authorization': 'Bearer ' + token}
        self.assertEqual(self.client.get('/api/v1/netcontrol/devices/', headers=headers).json()['devices'][0]['name'], 'Próprio')
        self.client.force_login(self.admin)
        self.client.post('/netcontrol/agents/', {'revoke': CollectorAgent.objects.get().pk})
        self.assertFalse(ApiKey.objects.get().enabled)
        self.client.logout()
        self.assertEqual(self.client.get('/api/v1/netcontrol/devices/', headers=headers).status_code, 401)

    def test_read_only_token_cannot_ingest_or_receive_credentials(self):
        agent('painel', can_ingest=False, can_read=True)
        headers = {'Authorization': 'Bearer painel'}
        self.assertEqual(len(self.client.get('/api/v1/netcontrol/status/', headers=headers).json()['devices']), 1)
        self.assertEqual(self.client.post('/api/v1/netcontrol/ingest/', '{}', content_type='application/json', headers=headers).status_code, 401)
        self.assertEqual(self.client.get('/api/v1/netcontrol/devices/?credentials=1', headers=headers, secure=True).status_code, 403)
