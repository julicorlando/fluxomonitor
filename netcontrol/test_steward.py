"""Relatório para o síndico: contas, falsos alertas, acesso e PDF."""
import re
import zlib
from base64 import a85decode
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from flow.services import ZONE
from helpdesk.models import Contact, Ticket

from .models import HourlyStat, Interface, NetworkIncident, Provider
from .steward import gather, supply_name
from .steward_pdf import render_pdf
from .testing import asset, company, sample, user
from .ingest import clean_sample, record_sample

URL = '/netcontrol/reports/sindico/'


def text_of(pdf):
    """Texto do PDF sem biblioteca extra: as fontes padrão gravam cp1252 entre parênteses."""
    result = ''
    for raw in re.findall(rb'stream\r?\n(.*?)endstream', pdf, re.S):
        try:
            page = zlib.decompress(a85decode(raw.strip(), adobe=False) if raw.strip().endswith(b'~>') is False else a85decode(b'<~' + raw.strip(), adobe=True))
        except (ValueError, zlib.error):
            continue
        for part in re.findall(rb'\((.*?)(?<!\\)\) Tj', page):
            part = re.sub(rb'\\([0-7]{3})', lambda m: bytes([int(m[1], 8)]), part)
            result += re.sub(rb'\\(.)', rb'\1', part).decode('cp1252') + '\n'
    return result


class StewardTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.today = self.now.astimezone(ZONE).date()
        self.start = self.today - timedelta(days=5)
        self.staff = user('operador', 'SC', is_staff=True)
        self.router = asset('MikroTik', 'SC', kind='router', protocol='ros_api', ip='192.168.30.1')
        self.sala = asset('Roteador Sala', 'SC', kind='router', protocol='http_icmp', ip='10.0.1.62')
        port = Interface.objects.create(asset=self.router, index=1, name='pppoe-dtel')
        Provider.objects.create(name='DTEL', router=self.router, ip='138.0.0.1', port=port, state='up')
        self.begin = self.now - timedelta(days=2)
        hour = self.begin.replace(minute=0, second=0, microsecond=0)
        HourlyStat.objects.create(asset=self.router, hour=hour, up_seconds=3600, samples=60)
        HourlyStat.objects.create(asset=self.sala, hour=hour, up_seconds=1800, down_seconds=1800, samples=60)
        self.false = NetworkIncident.objects.create(asset=self.sala, kind='offline', opened_at=hour, resolved_at=hour + timedelta(minutes=30))
        NetworkIncident.objects.create(asset=self.router, kind='provider', interface=port, opened_at=hour, resolved_at=hour + timedelta(minutes=12))
        self.client.force_login(self.staff)

    def data(self, ignored=(), who=None, **extra):
        return gather(who or self.staff, [self.router, self.sala], self.start, self.today, ignored, now=self.now, **extra)

    def test_false_alarm_leaves_the_account(self):
        data = self.data()
        self.assertEqual((data['availability'], data['falls'], data['skipped'], data['providers'][0]['falls'], data['providers'][0]['downtime']), (75.0, 1, 0, 1, '12 min'))
        data = self.data([self.false.pk])
        self.assertEqual((data['availability'], data['falls'], data['skipped'], len(data['events'])), (100.0, 0, 1, 1))
        self.assertIsNotNone(data['since'])
        self.assertIn('Internet', [kind for kind, _ in data['attention']])

    def test_supplies_in_plain_words(self):
        names = {'Magenta Imaging Unit, Phaser 7500, P/N 108R00861': 'Unidade de imagem magenta (código 108R00861)',
                 'Black Toner Cartridge': 'Toner preto', 'Peça X': 'Peça X'}
        for name, expected in names.items():
            self.assertEqual(supply_name({'name': name, 'color': ''}), expected)

    def test_printer_pages_and_purchases(self):
        printer = asset('Phaser', 'SC', kind='printer', ip='192.168.30.92')
        for days, pages in ((9, 100), (1, 250)):
            at = self.now - timedelta(days=days)
            supplies = [{'name': 'Magenta Imaging Unit', 'percent': 7, 'status': 'measured', 'toner': False, 'color': ''}, {'name': 'Black Toner', 'percent': 60, 'status': 'measured', 'toner': True, 'color': ''}]
            raw = sample(printer, at, printer={'state': 'idle', 'errors': [], 'pages': pages, 'supplies': supplies, 'trays': [], 'alerts': []})
            record_sample(printer.pk, clean_sample(raw, self.now), str(days), now=self.now)
        printer.refresh_from_db()
        data = gather(self.staff, [printer], self.start, self.today, now=self.now)
        self.assertEqual((data['pages'], data['printers'][0]['supplies']), (150, 'Unidade de imagem magenta: 7%'))
        self.assertEqual(data['attention'][0], ('Comprar agora', 'Unidade de imagem magenta da Phaser: restam 7%.'))

    def test_tickets_follow_the_companies_of_the_user(self):
        for code in ('SC', 'PDU'):
            contact = Contact.objects.create(company=company(code), name='Pessoa', phone=f'55819999999{len(code)}', email='a@b.co')
            Ticket.objects.create(company=company(code), number=1, code=f'{code}-1', contact=contact, requester_name='Nome Sigiloso', requester_phone='5581', requester_email='a@b.co', target='x', description='y')
        self.now = timezone.now()
        self.assertEqual(self.data()['support']['opened'], 1)
        self.assertIsNone(self.data(tickets=False)['support'])

    def test_download(self):
        page = self.client.get(URL)
        self.assertContains(page, 'Roteador Sala')
        form = {'start': str(self.start), 'end': str(self.today), 'author': 'Júlio 😀', 'role': 'TI', 'recipient': 'Sr. <b>José</b> & Cia', 'company': company('SC').pk, 'tickets': 'on',
                'done': 'Troca do roteador\n\n- Novo Wi-Fi', 'requests': 'Compra de switch', 'ignore': [str(self.false.pk), 'x'], 'pdf': '1'}
        response = self.client.post(URL, form)
        self.assertEqual((response.status_code, response['Content-Type'], response.content[:4]), (200, 'application/pdf', b'%PDF'))
        self.assertIn('sindico', response['Content-Disposition'])
        text = text_of(response.content).replace('\n', '')
        for expected in ('Troca do roteador', 'Novo Wi-Fi', 'Compra de switch', 'Sr. <b>José</b> & Cia', 'DTEL', 'falso alerta'):
            self.assertIn(expected, text)
        self.assertNotIn('Roteador Sala', text)

    def test_empty_period_still_prints(self):
        data = gather(self.staff, [], self.start, self.today, now=self.now)
        self.assertEqual(render_pdf(data, {}, self.now)[:4], b'%PDF')

    def test_validation_and_access(self):
        for start, end in ((self.today, self.start), (self.today - timedelta(days=200), self.today), (self.today, self.today + timedelta(days=1))):
            self.assertEqual(self.client.post(URL, {'start': str(start), 'end': str(end), 'pdf': '1'}).status_code, 400)
        self.assertEqual(self.client.get(URL + '?start=abc&end=2026-99-99').status_code, 200)
        self.client.force_login(user('alheio', 'PDU', is_staff=True))
        self.assertNotContains(self.client.get(URL), 'Roteador Sala')
        self.assertEqual(self.client.post(URL, {'start': str(self.start), 'end': str(self.today), 'company': company('SC').pk, 'pdf': '1'}).status_code, 400)
        self.client.force_login(user('leitor', 'SC'))
        self.assertEqual(self.client.get(URL).status_code, 302)
