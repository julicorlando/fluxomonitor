"""Impressoras: leitura da Printer-MIB, incidentes, contador e telas."""
from datetime import timedelta

from django.test import SimpleTestCase
from django.utils import timezone

from flow.models import NotificationConfig, SystemNotice

from .models import NetworkIncident
from .printers import usage
from .test_agent import local
from .test_api import STATUS, ApiTestCase
from .testing import sample, user

TABLES = {
    'state': {(1,): 3}, 'errors': {(1,): b'\x20'}, 'pages': {(1, 1): 579383}, 'page_unit': {(1, 1): 7},
    'colorant': {(1, 1): b'cyan', (1, 2): b'black'},
    's_name': {(1, 1): b'Cyan Toner\x00', (1, 2): b'Black Toner', (1, 3): b'Unidade de imagem', (1, 4): b'Fus\xe3o'},
    's_color': {(1, 1): 1, (1, 2): 2, (1, 3): 0}, 's_type': {(1, 1): 21, (1, 2): 3, (1, 3): 9, (1, 4): 15},
    's_max': {(1, 1): 17800, (1, 2): 100, (1, 3): -2, (1, 4): 100}, 's_level': {(1, 1): 890, (1, 2): 60, (1, 3): -3, (1, 4): -2},
    't_name': {(1, 1): b'Bandeja 1 (MPT)', (1, 2): b''}, 't_level': {(1, 1): 0, (1, 2): -3}, 't_max': {(1, 1): 100, (1, 2): 500},
    't_media': {(1, 1): b'Papel comum'}, 'a_severity': {(1, 7): 4}, 'a_text': {(1, 7): b'Toner ciano baixo'}}


class PrinterMibTests(SimpleTestCase):
    def test_levels_errors_and_counter(self):
        data = local.parse_printer(TABLES)
        self.assertEqual((data['state'], data['errors'], data['pages']), ('idle', ['low_toner'], 579383))
        self.assertEqual([(s['name'], s['color'], s['toner'], s['percent'], s['status']) for s in data['supplies']], [
            ('Cyan Toner', 'cyan', True, 5, 'measured'), ('Black Toner', 'black', True, 60, 'measured'),
            ('Unidade de imagem', '', False, None, 'some'), ('Fusão', '', False, None, 'unknown')])
        self.assertEqual([(t['name'], t['percent'], t['status']) for t in data['trays']], [('Bandeja 1 (MPT)', 0, 'empty'), ('Bandeja 2', None, 'some')])
        self.assertEqual(data['alerts'], [{'critical': False, 'message': 'Toner ciano baixo'}])

    def test_empty_answer_and_second_error_octet(self):
        self.assertEqual(local.parse_printer({})['pages'], None)
        self.assertEqual(local.parse_printer({'errors': {(1,): b'\x04\x04'}})['errors'], ['jammed', 'input_empty'])
        self.assertIsNone(local.parse_printer({'pages': {(1, 1): 90}, 'page_unit': {(1, 1): 11}})['pages'])


class PrinterTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        self.asset.kind = 'printer'
        self.asset.save()
        NotificationConfig.objects.create(pk=1, enabled=True, recipient='5581999999999', activated_at=timezone.now())
        self.start = timezone.now() - timedelta(minutes=20)

    def at(self, minute, printer=None, **changes):
        data = {**local.parse_printer(TABLES), **(printer or {}), **changes}
        item = sample(self.asset, self.start + timedelta(minutes=minute), checks={'management': True}, printer=data)
        return self.send(item).json()

    def test_low_toner_opens_waits_and_resolves(self):
        self.assertEqual(len(self.at(0)['accepted']), 1)
        incident = NetworkIncident.objects.get()
        self.assertEqual(incident.kind, 'supply')
        self.assertIn('Cyan Toner 5%', incident.detail)
        self.assertFalse(SystemNotice.objects.exists())
        self.at(5)
        self.assertIn('Suprimento baixo', SystemNotice.objects.get().title)
        self.at(6, errors=[], supplies=[])
        self.assertIsNotNone(NetworkIncident.objects.get().resolved_at)

    def test_quick_paper_refill_sends_no_message(self):
        clean = {'supplies': [], 'errors': []}
        self.at(0, clean, errors=['no_paper', 'low_paper'])
        self.assertEqual(NetworkIncident.objects.get().kind, 'printer')
        self.at(3, clean)
        self.assertIsNotNone(NetworkIncident.objects.get().resolved_at)
        self.assertFalse(SystemNotice.objects.exists())

    def test_pages_use_the_reading_before_the_period(self):
        now = timezone.now()
        for days, pages in ((31, 100), (3, 180), (0, 200)):
            data = {**local.parse_printer({}), 'pages': pages}
            # Samples older than 30 days are refused by the API, so the first one is aged afterwards.
            self.send(sample(self.asset, now - timedelta(days=min(days, 29)), printer=data))
            if days > 29:
                self.asset.samples.update(collected_at=now - timedelta(days=days))
        result = usage(self.asset, now)
        self.assertEqual((result['today']['pages'], result['month']['pages']), (20, 100))
        self.send(sample(self.asset, now + timedelta(seconds=1), printer={**local.parse_printer({}), 'pages': 5}))
        self.assertIsNone(usage(self.asset, now)['month']['pages'])

    def test_invalid_printer_is_rejected_without_server_error(self):
        for changes in ({'state': 'x'}, {'state': []}, {'errors': ['x']}, {'errors': [{}]}, {'pages': -1}, {'supplies': [{'name': 'a', 'status': 'x'}]},
                        {'supplies': [{'name': 'a', 'status': []}]}, {'supplies': [{'name': 'a', 'status': 'measured', 'percent': 101}]}, {'trays': 3}):
            self.assertEqual(len(self.at(0, **changes)['rejected']), 1, changes)

    def test_panel_and_detail_page(self):
        self.client.force_login(user('leitor', 'PDU'))
        page = f'/netcontrol/devices/{self.asset.pk}/'
        self.assertContains(self.client.get(page), '1.1.0')
        self.at(19)
        device = self.client.get(STATUS).json()['devices'][0]['printer']
        self.assertEqual((device['pages'], device['supplies'][0]['low'], device['problems'][0]['label']), (579383, True, 'Toner baixo'))
        response = self.client.get(page)
        for text in ('579.383', 'Cyan Toner', '5%', 'Bandeja 1 (MPT)', 'Vazio', 'Toner ciano baixo', 'Toner baixo'):
            self.assertContains(response, text)
