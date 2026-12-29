"""Horário de funcionamento: PDV desligado fora do expediente não é indisponibilidade."""
from datetime import datetime, time, timedelta
from unittest.mock import patch

from django.test import TestCase

from flow.services import ZONE

from .ingest import clean_sample, finish_batch, record_sample
from .models import DeviceSample, HourlyStat, NetworkIncident
from .reports import build
from .schedule import is_open, seconds
from .status import panel
from .steward import gather
from .testing import asset, sample, user

HOURS = {'work_open': time(9), 'work_close': time(23), 'sunday_open': time(12), 'sunday_close': time(21)}


def moment(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=ZONE)


class ScheduleTests(TestCase):
    def feed(self, item, start, end, up, step=2):
        stamps = []
        while start < end:
            record_sample(item.pk, clean_sample(sample(item, start, icmp=up), start), str(start), now=start)
            stamps.append(start)
            start += timedelta(minutes=step)
        finish_batch({item.pk: stamps}, start)

    def pdv(self, **fields):
        return asset('PDV 01', 'SC', kind='other', protocol='http_icmp', ip='10.0.1.16', **fields)

    def test_windows(self):
        item = self.pdv(**HOURS)
        # 26/12/2026 é sábado e 27/12/2026 é domingo.
        for at, expected in ((moment(26, 8, 59), False), (moment(26, 9), True), (moment(26, 22, 59), True), (moment(26, 23), False),
                             (moment(27, 11, 59), False), (moment(27, 12), True), (moment(27, 21), False)):
            self.assertEqual(is_open(item, at), expected, at)
        self.assertEqual(seconds(item, moment(26, 0), moment(28, 0)), (14 + 9) * 3600)
        self.assertEqual(seconds(self.pdv(), moment(26, 0), moment(28, 0)), 48 * 3600)

    @patch('netcontrol.ingest.notify')
    def test_night_is_not_an_outage(self, notify):
        item = self.pdv(**HOURS)
        self.feed(item, moment(28, 22), moment(28, 23), True)
        self.feed(item, moment(28, 23), moment(29, 9), False, 5)
        item.refresh_from_db()
        self.assertEqual((item.last_status, NetworkIncident.objects.count(), notify.called), ('closed', 0, False))
        state = panel([item], moment(29, 8, 56))
        self.assertEqual((state['devices'][0]['status_label'], state['summary']['offline'], state['summary']['attention']), ('Fora do horário', 0, 0))
        self.feed(item, moment(29, 9), moment(29, 10), True)
        row = build([item], moment(28, 0).date(), moment(29, 0).date(), moment(29, 10))['rows'][0]
        self.assertEqual((row['availability'], row['down'], row['up'], row['coverage']), (100.0, 0, 7200, 100))

    def test_real_outage_ends_with_the_working_day(self):
        item = self.pdv(**HOURS)
        self.feed(item, moment(28, 21), moment(28, 22), True)
        self.feed(item, moment(28, 22), moment(28, 23, 30), False)
        incident = NetworkIncident.objects.get()
        self.assertEqual((incident.opened_at, incident.resolved_at), (moment(28, 22), moment(28, 23)))
        row = build([item], moment(28, 0).date(), moment(28, 0).date(), moment(29, 0))['rows'][0]
        self.assertEqual((row['falls'], row['down'], row['availability']), (1, 3600, 50.0))

    def test_saving_the_schedule_rewrites_the_history(self):
        item, staff = self.pdv(collection_mode='central'), user('operador', 'SC', is_staff=True)
        self.feed(item, moment(28, 22), moment(28, 23), True)
        self.feed(item, moment(28, 23), moment(29, 9), False, 2)
        self.feed(item, moment(29, 9), moment(29, 10), True)
        day = (moment(28, 0).date(), moment(29, 0).date())
        self.assertLess(gather(staff, [item], *day, now=moment(29, 10))['availability'], 20)
        self.client.force_login(staff)
        fields = {'name': 'PDV 01', 'kind': 'other', 'company': item.company_id, 'criticality': 'normal', 'ip': item.ip, 'collection_mode': 'central', 'protocol': 'http_icmp',
                  'expected_interval': 60, 'latency_alert_ms': 100, 'sla_target': '99.50', 'enabled': 'on'}
        url = f'/netcontrol/devices/{item.pk}/edit/'
        for wrong in ({'work_open': '09:00'}, {'work_open': '23:00', 'work_close': '09:00'}, {'sunday_open': '12:00', 'sunday_close': '21:00'}):
            self.assertEqual(self.client.post(url, {**fields, **wrong}).status_code, 400)
        with patch('netcontrol.availability.timezone.now', return_value=moment(29, 10)):
            self.assertEqual(self.client.post(url, {**fields, **{k: v.strftime('%H:%M') for k, v in HOURS.items()}}).status_code, 302)
        item.refresh_from_db()
        self.assertEqual(item.work_close, time(23))
        data = gather(staff, [item], *day, now=moment(29, 10))
        self.assertEqual((data['availability'], data['falls'], data['events'], data['scheduled']), (100.0, 0, [], True))
        self.assertNotContains(self.client.get(f'/netcontrol/devices/{item.pk}/'), 'não respondeu às verificações')
        self.assertEqual(sum(HourlyStat.objects.values_list('samples', flat=True)), DeviceSample.objects.count())
