"""Agente local: fila, coleta e integração com um servidor GesTi de teste."""
import importlib.util
import json
import logging
import socket
import struct
import tempfile
import threading
from datetime import timedelta
from pathlib import Path
from unittest import skipUnless
from unittest.mock import patch

from django.test import LiveServerTestCase, SimpleTestCase, override_settings

from .models import CollectorAgent, DeviceSample, NetworkIncident
from .testing import agent as create_agent, asset

SOURCE = Path(__file__).resolve().parent.parent / 'agent_netcontrol' / 'agent_netcontrol.py'
spec = importlib.util.spec_from_file_location('agent_netcontrol_under_test', SOURCE)
local = importlib.util.module_from_spec(spec)
spec.loader.exec_module(local)
HAS_ROUTEROS = importlib.util.find_spec('librouteros') is not None

WINDOWS_PT = """Disparando 192.168.0.1 com 32 bytes de dados:
Resposta de 192.168.0.1: bytes=32 tempo=2ms TTL=64
Resposta de 192.168.0.1: bytes=32 tempo<1ms TTL=64
Esgotado o tempo limite do pedido.
Resposta de 192.168.0.1: bytes=32 tempo=3ms TTL=64
"""
WINDOWS_UNREACHABLE = "Resposta de 192.168.0.50: Host de destino inacessível.\n" * 4
LINUX = """PING 192.168.0.1 (192.168.0.1) 56(84) bytes of data.
64 bytes from 192.168.0.1: icmp_seq=1 ttl=64 time=0.40 ms
64 bytes from 192.168.0.1: icmp_seq=2 ttl=64 time=0.60 ms

--- 192.168.0.1 ping statistics ---
2 packets transmitted, 2 received, 0% packet loss, time 201ms
"""
RESOURCE = {'uptime': '1w2d3h4m5s', 'cpu-load': '7', 'free-memory': '64', 'total-memory': '256', 'version': '7.16', 'board-name': 'hEX'}
INTERFACES = [
    {'.id': '*1', 'name': 'ether1-WAN', 'type': 'ether', 'running': 'true', 'rx-byte': '1000', 'tx-byte': '2000', 'rx-error': '1', 'tx-error': '0', 'mac-address': 'AA:BB:CC:00:00:01'},
    {'.id': '*A', 'name': 'bridge', 'type': 'bridge', 'running': 'true', 'rx-byte': '5', 'tx-byte': '5'}]
LEASES = [{'address': '192.168.0.10', 'comment': 'CRÍTICO servidor', 'status': 'bound'}, {'address': '192.168.0.11', 'status': 'waiting'}]
LOGS = [{'.id': '*5', 'time': '10:00:00', 'topics': 'interface,info', 'message': 'ether2 link down'},
        {'.id': '*6', 'time': '10:01:00', 'topics': 'system,info', 'message': 'config changed'},
        {'.id': '*7', 'time': '10:02:00', 'topics': 'system,error,critical', 'message': 'login failure'}]


def ros_word(text):
    data = text.encode('utf-8')
    return (bytes([len(data)]) if len(data) < 0x80 else struct.pack('>H', len(data) | 0x8000)) + data


class FakeRouter(threading.Thread):
    """Fala o protocolo da API RouterOS o bastante para exercitar a biblioteca real."""
    ANSWERS = {'/system/resource/print': [RESOURCE], '/system/health/print': [{'name': 'temperature', 'value': '44'}, {'name': 'voltage', 'value': '24.2'}],
               '/interface/print': INTERFACES, '/interface/ethernet/print': [{'.id': '*1', 'name': 'ether1-WAN', 'rx-fcs-error': '1'}],
               '/interface/ethernet/monitor': [{'name': 'ether1-WAN', 'rate': '1Gbps'}], '/ip/dhcp-server/lease/print': LEASES, '/log/print': LOGS}

    def __init__(self):
        super().__init__(daemon=True)
        self.listener = socket.create_server(('127.0.0.1', 0))
        self.port = self.listener.getsockname()[1]
        self.start()

    def run(self):
        while True:
            try:
                client, _ = self.listener.accept()
            except OSError:
                return
            with client:
                try:
                    self.serve(client.makefile('rb'), client)
                except (OSError, IndexError):
                    pass

    def serve(self, stream, client):
        while True:
            words = []
            while True:
                size = stream.read(1)[0]
                if size >= 0x80:
                    size = (size & 0x3F) << 8 | stream.read(1)[0]
                if not size:
                    break
                words.append(stream.read(size).decode())
            if words[0] == '/login':
                good = '=password=senha-api' in words
                reply = [['!done']] if good else [['!trap', '=message=invalid user name or password (6)'], ['!done']]
            else:
                reply = [['!re', *(f'={k}={v}' for k, v in row.items())] for row in self.ANSWERS.get(words[0], [])] + [['!done']]
            client.sendall(b''.join(b''.join(map(ros_word, sentence)) + b'\0' for sentence in reply))


class AgentUnitTests(SimpleTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.store = local.Store(self.folder / 'fila.sqlite3')
        self.addCleanup(self.store.db.close)

    def config(self, **values):
        lines = {'GESTI_URL': 'https://gesti.exemplo', 'GESTI_TOKEN': 'token-agente', **values}
        path = self.folder / 'config.env'
        path.write_text('\n'.join(f'{k}={v}' for k, v in lines.items()), encoding='utf-8')
        return local.load_config(path)

    def test_ping_output_in_portuguese_and_english(self):
        self.assertEqual(local.parse_ping(WINDOWS_PT, 4), {'icmp': True, 'packet_loss': 25.0, 'latency_ms': 2.0})
        self.assertEqual(local.parse_ping(LINUX, 2), {'icmp': True, 'packet_loss': 0.0, 'latency_ms': 0.5})
        # Windows exits with code 0 here; the missing TTL is what tells it apart.
        self.assertEqual(local.parse_ping(WINDOWS_UNREACHABLE, 4), {'icmp': False, 'packet_loss': 100.0, 'latency_ms': None})

    def test_configuration_requires_https_and_token(self):
        self.assertEqual(self.config(GESTI_URL='https://gesti.exemplo/')['GESTI_URL'], 'https://gesti.exemplo')
        for bad in ({'GESTI_URL': 'http://gesti.exemplo'}, {'GESTI_TOKEN': ''}, {'WORKERS': 'muitos'}):
            with self.assertRaises(local.AgentError):
                self.config(**bad)

    def test_queue_survives_restart_and_ignores_duplicates(self):
        self.store.add([{'event_id': 'a', 'n': 1}, {'event_id': 'b', 'n': 2}])
        self.store.add([{'event_id': 'a', 'n': 9}])
        reopened = local.Store(self.folder / 'fila.sqlite3')
        self.addCleanup(reopened.db.close)
        self.assertEqual([(i, p['n']) for i, p in reopened.batch()], [('a', 1), ('b', 2)])
        self.assertEqual(len(reopened.batch(max_bytes=1)), 1)
        reopened.remove(['a'])
        self.assertEqual(self.store.depth(), 1)

    def test_counters_become_rates_and_ignore_resets(self):
        collector = local.Collector(self.config(), self.store)
        def read(rx, err, at):
            row = {'index': 1, 'name': 'e1', 'status': 'online', 'physical': True, 'mac': '', 'speed_bps': None, 'rx': rx, 'tx': None, 'err': err, 'crc': 0}
            result = collector.rates(1, [row], at)[0]
            return result['rx_bps'], result['errors']
        self.assertEqual(read(1000, 5, 0), (None, 0))
        self.assertEqual(read(2000, 8, 10), (800, 3))
        self.assertEqual(read(10, 0, 20), (None, 0))
        self.assertEqual(read(20, 1, 30), (8, 1))

    def test_routeros_parsing(self):
        data = local.parse_routeros(RESOURCE, [{'temperature': '39', 'voltage': '12.1'}], INTERFACES, [], [], LEASES, LOGS, 4)
        self.assertEqual((data['system']['uptime_seconds'], data['system']['memory_percent'], data['system']['temperature_c']), (788645, 75.0, 39.0))
        self.assertEqual([(p['index'], p['physical']) for p in data['ports']], [(2, True), (11, False)])
        self.assertEqual((data['dhcp']['total'], data['dhcp']['bound'], len(data['dhcp']['critical'])), (2, 1, 1))
        self.assertEqual([e['message'] for e in data['logs']], ['10:00:00 ether2 link down', '10:02:00 login failure'])
        first = local.parse_routeros(RESOURCE, [], [], [], [], None, LOGS, None)
        self.assertEqual((first['logs'], first['last_log'], 'dhcp' in first), ([], 7, False))
        restarted = local.parse_routeros(RESOURCE, [], [], [], [], None, LOGS, 900)
        self.assertEqual(len(restarted['logs']), 2)
        self.assertEqual([local.ros_text(t.encode(code).decode('latin-1')) for t, code in (('Crítico', 'utf-8'), ('Crítico', 'cp1252'))], ['Crítico'] * 2)

    def test_snmp_parsing(self):
        data = local.parse_snmp({'uptime': 12345, 'descr': 'Intelbras SG'}, {
            'descr': {1: 'GigabitEthernet1/0/1', 7: 'VLAN 1'}, 'type': {1: 6, 7: 135}, 'oper': {1: 1, 7: 2}, 'mac': {1: b'\x58\x10\x8c\x74\xc3\xe1'},
            'high_speed': {1: 1000}, 'rx64': {1: 10}, 'tx64': {1: 20}, 'in_err': {1: 3}, 'out_err': {1: 4}, 'cpu': {1: 10, 2: 30},
            'st_type': {5: '1.3.6.1.2.1.25.2.1.2'}, 'st_size': {5: 200}, 'st_used': {5: 50}})
        self.assertEqual((data['system']['uptime_seconds'], data['system']['cpu_percent'], data['system']['memory_percent']), (123, 20, 25))
        self.assertEqual((data['ports'][0]['speed_bps'], data['ports'][0]['err'], data['ports'][0]['mac']), (10 ** 9, 7, '58:10:8C:74:C3:E1'))
        self.assertFalse(data['ports'][1]['physical'])
        vlan = local.parse_snmp({'uptime': 1}, {'name': {9: 'Vlan-interface1'}, 'type': {9: 6}, 'oper': {9: 1}})
        self.assertFalse(vlan['ports'][0]['physical'])

    @skipUnless(HAS_ROUTEROS, 'librouteros não instalado')
    def test_real_routeros_library_against_protocol_server(self):
        router = FakeRouter()
        self.addCleanup(router.listener.close)
        device = {'ip': '127.0.0.1', 'port': router.port, 'username': 'monitor', 'credentials': {'password': 'senha-api'}}
        data = local.collect_routeros(device, 4)
        self.assertEqual((data['system']['temperature_c'], data['system']['voltage_v']), (44.0, 24.2))
        self.assertEqual((data['ports'][0]['speed_bps'], data['ports'][0]['crc']), (10 ** 9, 1))
        self.assertEqual(data['dhcp']['critical'][0]['comment'], 'CRÍTICO servidor')
        with self.assertRaises(local.AgentError) as failure:
            local.collect_routeros({**device, 'credentials': {'password': 'senha-errada'}}, None)
        self.assertNotIn('senha-errada', str(failure.exception))

    def test_secrets_are_removed_from_logs(self):
        redactor = local.Redactor()
        redactor.add('leitura-secreta', None, 'abc')
        record = logging.LogRecord('agent', logging.ERROR, __file__, 1, 'falha com %s', ('leitura-secreta',), None)
        redactor.filter(record)
        self.assertEqual(record.getMessage(), 'falha com [oculto]')

    def test_token_is_not_forwarded_on_redirect(self):
        self.assertIsNone(local.NoRedirect().redirect_request(None, None, 302, '', {}, 'https://outro.exemplo'))


@override_settings(SECURE_PROXY_SSL_HEADER=None)
class AgentIntegrationTests(LiveServerTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'config.env'
        self.device = asset(secret={'community': 'leitura-secreta'}, expected_interval=30)
        create_agent(deliver_credentials=True)
        self.configure(self.live_server_url)

    def configure(self, url):
        self.path.write_text(f'GESTI_URL={url}\nGESTI_TOKEN=token-agente\nALLOW_INSECURE_HTTP=1\n', encoding='utf-8')
        if hasattr(self, 'agent'):
            self.agent.store.db.close()
        self.agent = local.Agent(local.load_config(self.path))
        self.addCleanup(self.agent.store.db.close)

    def collect(self, up=True):
        answer = {'icmp': up, 'packet_loss': 0 if up else 100, 'latency_ms': 1.5 if up else None}
        with patch.object(local, 'ping', return_value=answer), patch.object(local, 'collect_snmp', return_value={
                'system': {'uptime_seconds': 10}, 'ports': [{'index': 1, 'name': 'gi1', 'status': 'online', 'physical': True, 'mac': '',
                'speed_bps': 10 ** 9, 'rx': 1, 'tx': 1, 'err': 0, 'crc': 0}]}, side_effect=None if up else local.AgentError('sem resposta')) as snmp:
            self.agent.due.clear()
            self.agent.tick()
        return snmp

    def test_complete_cycle_with_credentials_delivered_by_the_server(self):
        with patch('django.core.handlers.wsgi.WSGIRequest.is_secure', return_value=True):
            snmp = self.collect()
        self.assertEqual(snmp.call_args.args[0]['credentials'], {'community': 'leitura-secreta'})
        self.agent.send()
        self.assertEqual(self.agent.store.depth(), 0)
        self.device.refresh_from_db()
        self.assertEqual((self.device.last_status, self.device.interfaces.get().name), ('online', 'gi1'))
        self.assertEqual(CollectorAgent.objects.get().version, local.VERSION)
        raw = b''.join(p.read_bytes() for p in self.path.parent.glob('agent_netcontrol.sqlite3*'))
        self.assertNotIn(b'leitura-secreta', raw)

    def test_offline_queue_is_resent_once_even_when_the_reply_is_lost(self):
        self.agent.refresh()
        self.configure('http://127.0.0.1:9')
        for up in (True, False, True):
            self.collect(up)
        with self.assertRaises(local.AgentError):
            self.agent.send()
        self.assertEqual(self.agent.store.depth(), 3)
        self.configure(self.live_server_url)
        # The server stores the batch, but the confirmation never arrives.
        real = self.agent.server.call
        def lost(*args):
            real(*args)
            raise local.AgentError('conexão perdida')
        with patch.object(self.agent.server, 'call', side_effect=lost), self.assertRaises(local.AgentError):
            self.agent.send()
        self.assertEqual((self.agent.store.depth(), DeviceSample.objects.count()), (3, 3))
        self.agent.send()
        self.assertEqual((self.agent.store.depth(), DeviceSample.objects.count()), (0, 3))
        self.assertIsNotNone(NetworkIncident.objects.get(kind='offline').resolved_at)

    def test_rejected_sample_leaves_the_queue(self):
        self.agent.refresh()
        self.collect()
        self.device.enabled = False
        self.device.save()
        self.agent.send()
        self.assertEqual((self.agent.store.depth(), DeviceSample.objects.count()), (0, 0))

    def test_isolated_computer_does_not_report_devices_down(self):
        asset('Switch B', ip='192.168.0.2')
        self.agent.refresh()
        self.configure('http://127.0.0.1:9')
        self.collect(up=False)
        states = [payload['checks']['icmp'] for _, payload in self.agent.store.batch()]
        self.assertEqual(states, [None, None])
        # With GesTi reachable the computer is fine, so the devices really are down.
        self.configure(self.live_server_url)
        self.agent.store.remove([i for i, _ in self.agent.store.batch()])
        self.collect(up=False)
        self.assertEqual([p['checks']['icmp'] for _, p in self.agent.store.batch()], [False, False])

    def test_wrong_clock_is_corrected_by_the_server_time(self):
        reply = {'devices': [], 'server_time': (local.datetime.now(local.timezone.utc) + timedelta(hours=2)).isoformat()}
        with patch.object(self.agent.server, 'call', return_value=reply):
            self.agent.refresh()
        self.assertAlmostEqual(self.agent.offset.total_seconds(), 7200, delta=5)
        self.assertEqual(json.loads(json.dumps(self.agent.now()))[-6:], '+00:00')
