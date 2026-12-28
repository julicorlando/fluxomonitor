"""Dados fictícios para o teste do aplicativo em emulador: python manage.py shell < android/teste/dados.py"""
from django.utils import timezone

from netcontrol.models import NetworkIncident
from netcontrol.testing import asset, user

user('teste', is_staff=True, is_superuser=True)
live = {'last_status': 'online', 'last_checked': timezone.now() + timezone.timedelta(hours=2), 'collection_mode': 'central', 'code': 'SC'}
asset('MikroTik', kind='router', ip='192.168.30.1', **live)
asset('Servidor', kind='server', ip='10.0.0.17', protocol='rdp', **{k: v for k, v in live.items()})
printer = asset('Impressora do financeiro', kind='printer', ip='192.168.30.92', snapshot={'printer': {'pages': 150321, 'errors': [], 'trays': [],
    'supplies': [{'name': 'Toner Preto', 'percent': 8, 'empty': False}, {'name': 'Toner Ciano', 'percent': 64, 'empty': False}]}}, **live)
NetworkIncident.objects.create(asset=printer, kind='attention', opened_at=timezone.now(), detail='Impressora do financeiro: Toner Preto em 8%.')
