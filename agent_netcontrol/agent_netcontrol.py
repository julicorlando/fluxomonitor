#!/usr/bin/env python3
"""Agente coletor local do GesTi (NetControl).

Roda em um computador da rede dos equipamentos, consulta MikroTik e switches em
modo somente leitura e envia as coletas ao GesTi por HTTPS. Sem internet, guarda
as coletas em SQLite e reenvia depois; o event_id evita duplicidade no servidor.

Uso:
  agent_netcontrol.py --check    testa a conexão e uma coleta, sem enviar
  agent_netcontrol.py --once     coleta e envia uma vez
  agent_netcontrol.py            executa continuamente
"""
import argparse
import asyncio
import http.client
import json
import logging
import logging.handlers
import os
import platform
import re
import socket
import sqlite3
import ssl
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

VERSION = '1.4.0'
BATCH = 25
BATCH_BYTES = 700_000
DEFAULTS = {'GESTI_URL': '', 'GESTI_TOKEN': '', 'AGENT_DB': 'agent_netcontrol.sqlite3', 'AGENT_LOG': 'agent_netcontrol.log',
            'CONFIG_REFRESH_SECONDS': '300', 'QUEUE_DAYS': '14', 'PING_COUNT': '4', 'WORKERS': '8', 'CA_FILE': '',
            'ALLOW_INSECURE_HTTP': '0'}
CREDENTIALS = ('password', 'community', 'auth_key', 'priv_key')
NEEDS = {'snmp': ('community',), 'ros_api': ('password',), 'snmpv3': (), 'http_icmp': ()}
log = logging.getLogger('agent')


class AgentError(Exception):
    """Falha com mensagem própria, sem dados sensíveis."""


# --- Configuração e log ---------------------------------------------------------------

def base_dir():
    return Path(sys.executable if getattr(sys, 'frozen', False) else __file__).resolve().parent


def load_config(path):
    values = dict(DEFAULTS)
    path = Path(path)
    if path.exists():
        for line in path.read_text(encoding='utf-8-sig').splitlines():
            line = line.strip()
            if line and not line.startswith('#') and '=' in line:
                key, value = line.split('=', 1)
                value = value.strip()
                if len(value) > 1 and value[0] == value[-1] and value[0] in '"\'':
                    value = value[1:-1]
                values[key.strip()] = value
    for key in set(values) | {k for k in os.environ if k.startswith('DEVICE_')}:
        values[key] = os.environ.get(key, values.get(key, ''))
    url = values['GESTI_URL'].rstrip('/')
    if not values['GESTI_TOKEN'] or not url:
        raise AgentError(f'Preencha GESTI_URL e GESTI_TOKEN em {path}.')
    if not url.startswith('https://') and not (url.startswith('http://') and values['ALLOW_INSECURE_HTTP'] == '1'):
        raise AgentError('GESTI_URL deve começar com https://')
    values['GESTI_URL'] = url
    for key, low, high in (('CONFIG_REFRESH_SECONDS', 30, 3600), ('QUEUE_DAYS', 1, 29), ('PING_COUNT', 1, 10), ('WORKERS', 1, 32)):
        try:
            values[key] = min(high, max(low, int(values[key])))
        except ValueError:
            raise AgentError(f'{key} deve ser um número inteiro.') from None
    for key in ('AGENT_DB', 'AGENT_LOG'):
        target = Path(values[key])
        values[key] = target if target.is_absolute() else path.resolve().parent / target
    return values


class Redactor(logging.Filter):
    """Última barreira: remove segredos conhecidos de qualquer linha de log."""
    def __init__(self):
        super().__init__()
        self.secrets = set()

    def add(self, *values):
        self.secrets.update(v for v in values if isinstance(v, str) and len(v) >= 4)

    def clean(self, message):
        for secret in sorted(self.secrets, key=len, reverse=True):
            message = message.replace(secret, '[oculto]')
        return message

    def filter(self, record):
        record.msg, record.args = self.clean(record.getMessage()), None
        # Tracebacks of the SNMP/API libraries may carry request objects.
        record.exc_info = record.exc_text = None
        return True


redactor = Redactor()


def setup_log(path):
    handlers = [logging.handlers.RotatingFileHandler(path, maxBytes=2_000_000, backupCount=3, encoding='utf-8')]
    if sys.stdout is not None:
        handlers.append(logging.StreamHandler(sys.stdout))
    for handler in handlers:
        handler.addFilter(redactor)
        handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
        log.addHandler(handler)
    log.setLevel(logging.INFO)
    log.propagate = False


# --- Fila local -----------------------------------------------------------------------

class Store:
    """Fila durável e pequenos estados. Nunca recebe credenciais."""
    def __init__(self, path):
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=30)
        with self.lock, self.db:
            self.db.execute('PRAGMA journal_mode=WAL')
            self.db.execute('PRAGMA synchronous=FULL')
            self.db.execute('CREATE TABLE IF NOT EXISTS queue (seq INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT UNIQUE NOT NULL, created REAL NOT NULL, payload TEXT NOT NULL)')
            self.db.execute('CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT NOT NULL)')

    def add(self, samples):
        with self.lock, self.db:
            self.db.executemany('INSERT OR IGNORE INTO queue (event_id, created, payload) VALUES (?, ?, ?)',
                                [(s['event_id'], time.time(), json.dumps(s, ensure_ascii=False)) for s in samples])

    def batch(self, limit=BATCH, max_bytes=BATCH_BYTES):
        with self.lock:
            rows = self.db.execute('SELECT event_id, payload FROM queue ORDER BY seq LIMIT ?', (limit,)).fetchall()
        chosen, size = [], 0
        for event_id, payload in rows:
            size += len(payload.encode('utf-8', 'replace'))
            if chosen and size > max_bytes:
                break
            chosen.append((event_id, json.loads(payload)))
        return chosen

    def remove(self, ids):
        with self.lock, self.db:
            self.db.executemany('DELETE FROM queue WHERE event_id = ?', [(i,) for i in ids])

    def depth(self):
        with self.lock:
            return self.db.execute('SELECT count(*) FROM queue').fetchone()[0]

    def expire(self, days):
        with self.lock, self.db:
            return self.db.execute('DELETE FROM queue WHERE created < ?', (time.time() - days * 86400,)).rowcount

    def get(self, key, default=None):
        with self.lock:
            row = self.db.execute('SELECT value FROM state WHERE key = ?', (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, key, value):
        with self.lock, self.db:
            self.db.execute('INSERT INTO state VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value', (key, json.dumps(value)))


# --- Comunicação com o GesTi ----------------------------------------------------------

class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Um redirecionamento levaria o token para outro endereço."""
    def redirect_request(self, *args, **kwargs):
        return None


class Server:
    def __init__(self, config):
        self.url, self.token = config['GESTI_URL'], config['GESTI_TOKEN']
        context = ssl.create_default_context(cafile=config['CA_FILE'] or None)
        self.opener = urllib.request.build_opener(NoRedirect, urllib.request.HTTPSHandler(context=context))

    def call(self, path, payload=None):
        body = None if payload is None else json.dumps(payload).encode()
        request = urllib.request.Request(self.url + path, data=body, headers={
            'Authorization': 'Bearer ' + self.token, 'Content-Type': 'application/json', 'Accept': 'application/json',
            'User-Agent': 'GesTi-NetControl-Agent/' + VERSION})
        try:
            with self.opener.open(request, timeout=30) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as error:
            hint = {401: 'token inválido ou revogado', 403: 'token sem permissão para credenciais ou conexão sem HTTPS',
                    413: 'envio grande demais'}.get(error.code, 'resposta inesperada')
            failure = AgentError(f'GesTi respondeu HTTP {error.code}: {hint}')
            failure.code = error.code
            raise failure from None
        except (OSError, ValueError, http.client.HTTPException) as error:
            raise AgentError(f'GesTi inacessível ({type(getattr(error, "reason", error)).__name__})') from None


# --- Verificações de disponibilidade --------------------------------------------------

def parse_ping(output, count):
    """Conta respostas pelo TTL: no Windows, "host inacessível" também sai com código 0."""
    replies = [line for line in output.splitlines() if re.search(r'ttl[=\s]', line, re.I)]
    times = [float(m.group(1).replace(',', '.')) for line in replies if (m := re.search(r'[=<]\s*([\d.,]+)\s*ms', line))]
    received = min(len(replies), count)
    return {'icmp': received > 0, 'packet_loss': round(100 * (count - received) / count, 1),
            'latency_ms': round(sum(times) / len(times), 2) if times else None}


def ping(ip, count=4):
    windows = platform.system() == 'Windows'
    command = ['ping', '-n', str(count), '-w', '1000', ip] if windows else ['ping', '-n', '-c', str(count), '-i', '0.3', '-W', '1', ip]
    try:
        result = subprocess.run(command, capture_output=True, timeout=count * 2 + 10, stdin=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except (OSError, subprocess.TimeoutExpired):
        return {'icmp': None, 'packet_loss': None, 'latency_ms': None}
    output = result.stdout.decode('utf-8', 'replace')
    if not windows and result.returncode not in (0, 1):
        return {'icmp': None, 'packet_loss': None, 'latency_ms': None}
    return parse_ping(output, count)


def check_web(ip, port, https):
    """Confirma que a página responde. Não envia credenciais, por isso aceita certificado próprio."""
    context = None
    if https:
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        try:
            context.set_ciphers('DEFAULT:@SECLEVEL=0')  # Older switch firmware.
        except ssl.SSLError:
            pass
    connection = http.client.HTTPSConnection(ip, port, timeout=5, context=context) if https else http.client.HTTPConnection(ip, port, timeout=5)
    try:
        connection.request('GET', '/')
        connection.getresponse()
        return True
    except (ssl.SSLError, http.client.HTTPException):
        return True  # The service answered, even with an outdated protocol.
    except OSError:
        return False
    finally:
        connection.close()


DISCOVER_SECONDS = 300
MAC = re.compile(r'(?:[0-9A-F]{2}:){5}[0-9A-F]{2}')


def parse_hosts(arp, leases, neighbors):
    """Aparelhos que o roteador conhece, um por MAC."""
    hosts = {}

    def note(row, ip, **extra):
        mac = str(row.get('mac-address', '')).upper()
        if not MAC.fullmatch(mac) or mac == '00:00:00:00:00:00':
            return
        host = hosts.setdefault(mac, {'mac': mac, 'ip': '', 'name': '', 'interface': '', 'platform': ''})
        host['ip'] = host['ip'] or str(ip or '')
        for key, value in extra.items():
            host[key] = host[key] or str(value or '')
    for row in arp or []:
        if not truth(row.get('invalid')) and not truth(row.get('disabled')) and row.get('complete') not in ('false', False):
            note(row, row.get('address'), interface=row.get('interface'))
    for row in leases or []:
        if row.get('status') == 'bound':
            note(row, row.get('active-address') or row.get('address'), name=row.get('comment') or row.get('host-name'))
    for row in neighbors or []:
        note(row, row.get('address') or row.get('address4'), name=row.get('identity'), interface=row.get('interface'),
             platform=' '.join(str(row[k]) for k in ('platform', 'board') if row.get(k)))
    return [h for h in hosts.values() if h['ip']][:1000]


# --- MikroTik: RouterOS API -----------------------------------------------------------

def whole(value):
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return None


def real(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def ros_uptime(value):
    parts = re.findall(r'(\d+)([wdhms])', str(value or ''))
    return sum(int(n) * {'w': 604800, 'd': 86400, 'h': 3600, 'm': 60, 's': 1}[u] for n, u in parts) if parts else None


def ros_speed(value):
    match = re.match(r'([\d.]+)\s*([MG])', str(value or ''))
    return int(float(match.group(1)) * {'M': 1e6, 'G': 1e9}[match.group(2)]) if match else None


def ros_text(value):
    """WinBox grava comentários em Windows-1252 ou UTF-8, conforme a versão."""
    if not isinstance(value, str):
        return value
    raw = value.encode('latin-1', 'replace')
    try:
        return raw.decode('utf-8')
    except UnicodeDecodeError:
        return raw.decode('cp1252', 'replace')


def truth(value):
    return value in (True, 'true', 'yes')


def plain(value):
    return ''.join(c for c in unicodedata.normalize('NFKD', str(value or '').lower()) if not unicodedata.combining(c))


def parse_routeros(resource, health, interfaces, ethernet, rates, leases, logs, last_log):
    total, free = real(resource.get('total-memory')), real(resource.get('free-memory'))
    system = {'uptime_seconds': ros_uptime(resource.get('uptime')), 'cpu_percent': real(resource.get('cpu-load')),
              'memory_percent': round(100 * (total - free) / total, 1) if total and free is not None else None,
              'version': str(resource.get('version', '')), 'model': str(resource.get('board-name', ''))}
    # RouterOS 7 lists name/value rows; version 6 returns one row with every field.
    readings = {row['name']: row.get('value') for row in health if 'name' in row} or (health[0] if health else {})
    system['temperature_c'] = next((v for k in ('temperature', 'cpu-temperature', 'board-temperature1') if (v := real(readings.get(k))) is not None), None)
    system['voltage_v'] = next((v for k in ('voltage', 'psu1-voltage') if (v := real(readings.get(k))) is not None), None)
    speeds = {row.get('name'): ros_speed(row.get('rate')) for row in rates}
    crc = {row.get('name'): whole(row.get('rx-fcs-error')) for row in ethernet}
    ports = []
    for row in interfaces:
        match = re.fullmatch(r'\*([0-9A-Fa-f]+)', str(row.get('.id', '')))
        name = str(row.get('name', ''))
        if not match or not name:
            continue
        errors = [whole(row.get(k)) for k in ('rx-error', 'tx-error')]
        ports.append({'index': int(match.group(1), 16) + 1, 'name': name, 'status': 'online' if truth(row.get('running')) else 'offline',
                      'physical': row.get('type') in ('ether', 'sfp', 'wlan', 'wifi'), 'mac': str(row.get('mac-address', '')),
                      'speed_bps': speeds.get(name), 'rx': whole(row.get('rx-byte')), 'tx': whole(row.get('tx-byte')),
                      'err': sum(e or 0 for e in errors) if any(e is not None for e in errors) else None, 'crc': crc.get(name)})
    result = {'system': system, 'ports': ports}
    if leases is not None:
        result['dhcp'] = {'total': len(leases), 'bound': sum(l.get('status') == 'bound' for l in leases), 'critical': [
            {'address': str(l.get('address', '')), 'mac': str(l.get('mac-address', '')), 'host': str(l.get('host-name', '')),
             'comment': str(l.get('comment', '')), 'status': str(l.get('status', ''))}
            for l in leases if 'critic' in plain(l.get('comment'))][:50]}
    numbered = [(int(str(row['.id'])[1:], 16), row) for row in logs if re.fullmatch(r'\*[0-9A-Fa-f]+', str(row.get('.id', '')))]
    newest = max((n for n, _ in numbered), default=last_log)
    if last_log is not None and newest is not None and newest < last_log:
        last_log = -1  # The router restarted and its log numbering began again.
    relevant = [row for n, row in numbered if last_log is not None and n > last_log and (
        {'error', 'critical', 'warning'} & set(str(row.get('topics', '')).split(',')) or 'link down' in str(row.get('message', '')).lower())]
    result['logs'] = [{'topics': str(row.get('topics', '')), 'message': f'{row.get("time", "")} {row.get("message", "")}'.strip()} for row in relevant[-30:]]
    result['last_log'] = newest
    return result


def parse_wan(addresses, routes, interfaces):
    """Endereços IP do roteador, com o estado da interface e quais saem para a internet agora."""
    running = {str(r.get('name', '')): truth(r.get('running')) and not truth(r.get('disabled')) for r in interfaces}
    paths = [str(r.get(key) or '') for r in routes or [] if truth(r.get('active')) and not truth(r.get('disabled'))
             for key in ('gateway', 'immediate-gw', 'gateway-status')]
    result = []
    for row in addresses:
        name, address = str(row.get('actual-interface') or row.get('interface') or ''), str(row.get('address', '')).split('/')[0]
        if not name or not address or truth(row.get('disabled')):
            continue
        # The gateway may be the interface itself, "IP%interface" (v7) or "IP reachable via interface" (v6).
        active = any(part == name or part.endswith('%' + name) or re.search(r'\svia\s+' + re.escape(name) + r'$', part)
                     for path in paths for part in path.split(','))
        result.append({'ip': address, 'remote': str(row.get('network', '')), 'interface': name,
                       'up': running.get(name, False) and not truth(row.get('invalid')), 'active': active})
    return result[:200]


def parse_present(watch, bridge, arp):
    """{MAC: visto agora?} para aparelhos que não respondem a ping."""
    # The bridge forgets a silent device after about five minutes.
    talking = {str(r.get('mac-address', '')).upper() for r in bridge or [] if not truth(r.get('local'))}
    for row in arp or []:
        state = str(row.get('status', ''))
        # Version 6 has no status: a complete entry may be old, so it only counts without a bridge.
        if state == 'reachable' or not state and bridge is None and truth(row.get('complete')) and truth(row.get('dynamic')):
            talking.add(str(row.get('mac-address', '')).upper())
    return {mac: mac in talking for mac in watch}


def collect_routeros(device, last_log):
    import librouteros
    from librouteros.exceptions import LibRouterosError
    options = {'port': device['port'], 'timeout': 10, 'encoding': 'latin-1'}
    if device['port'] == 8729:
        context = ssl.create_default_context()
        if not device.get('verify_tls'):
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
        options['ssl_wrapper'] = lambda sock: context.wrap_socket(sock, server_hostname=device['ip'])
    api = None
    try:
        api = librouteros.connect(device['ip'], device['username'], device['credentials']['password'], **options)

        def read(path, *words, required=False):
            try:
                return [{k: ros_text(v) for k, v in row.items()} for row in api.rawCmd(path, *words)]
            except LibRouterosError:
                if required:
                    raise
                return None  # Package or permission missing in this model.
        interfaces = read('/interface/print', required=True)
        # Internal ids instead of names, which may contain commas.
        ids = ','.join(row['.id'] for row in read('/interface/ethernet/print') or [] if '.id' in row)
        rates = (read('/interface/ethernet/monitor', '=numbers=' + ids, '=once=') or []) if ids else []
        leases = read('/ip/dhcp-server/lease/print')
        data = parse_routeros((read('/system/resource/print', required=True) or [{}])[0], read('/system/health/print') or [], interfaces,
                              read('/interface/ethernet/print', '=stats=') or [], rates, leases, read('/log/print') or [], last_log)
        addresses = read('/ip/address/print')
        if addresses is not None:
            data['wan'] = parse_wan(addresses, read('/ip/route/print', '?dst-address=0.0.0.0/0'), interfaces)
        bridge = read('/interface/bridge/host/print') if device.get('watch') or device.get('discover') else None
        if device.get('watch'):
            arp = read('/ip/arp/print')
            if bridge is not None or arp is not None:
                data['present'] = [{'mac': mac, 'seen': seen} for mac, seen in parse_present(device['watch'], bridge, arp).items()]
        if device.get('discover'):
            data['hosts'] = parse_hosts(read('/ip/arp/print'), leases, read('/ip/neighbor/print'))
            data['macs'] = {str(r.get('mac-address', '')).upper(): str(r.get('on-interface') or r.get('interface') or '')
                            for r in bridge or [] if not truth(r.get('local'))}
        return data
    except (LibRouterosError, OSError, UnicodeError) as error:
        raise AgentError(f'API MikroTik não respondeu ou recusou o acesso ({type(error).__name__})') from None
    finally:
        if api is not None:
            try:
                api.close()
            except Exception:
                pass


# --- Switches e MikroTik: SNMP v2c / v3 -----------------------------------------------

IF = '1.3.6.1.2.1.2.2.1.'
IFX = '1.3.6.1.2.1.31.1.1.1.'
COLUMNS = {'descr': IF + '2', 'type': IF + '3', 'speed': IF + '5', 'mac': IF + '6', 'oper': IF + '8', 'rx32': IF + '10', 'in_err': IF + '14',
           'tx32': IF + '16', 'out_err': IF + '20', 'name': IFX + '1', 'rx64': IFX + '6', 'tx64': IFX + '10', 'high_speed': IFX + '15',
           'crc': '1.3.6.1.2.1.10.7.2.1.3', 'cpu': '1.3.6.1.2.1.25.3.3.1.2', 'st_type': '1.3.6.1.2.1.25.2.3.1.2',
           'st_size': '1.3.6.1.2.1.25.2.3.1.5', 'st_used': '1.3.6.1.2.1.25.2.3.1.6', 'g_name': '1.3.6.1.4.1.14988.1.1.3.100.1.2',
           'g_value': '1.3.6.1.4.1.14988.1.1.3.100.1.3', 'g_unit': '1.3.6.1.4.1.14988.1.1.3.100.1.4'}
SCALARS = {'descr': '1.3.6.1.2.1.1.1.0', 'uptime': '1.3.6.1.2.1.1.3.0'}
MIKROTIK = {'voltage': '1.3.6.1.4.1.14988.1.1.3.8.0', 'temperature': '1.3.6.1.4.1.14988.1.1.3.10.0'}
ETHERNET_TYPES = {6, 62, 69, 71, 117}
# Intelbras reports its management interface with the Ethernet type.
VIRTUAL = re.compile(r'(?:vlan|loopback|bridge|null)', re.I)


def parse_snmp(scalars, tables):
    def column(name):
        return tables.get(name, {})
    system = {'uptime_seconds': int(scalars['uptime']) // 100 if scalars.get('uptime') is not None else None, 'model': str(scalars.get('descr') or '')[:120]}
    loads = [int(v) for v in column('cpu').values()]
    if loads:
        system['cpu_percent'] = min(100, round(sum(loads) / len(loads), 1))
    for index, kind in column('st_type').items():
        if str(kind).endswith('25.2.1.2') and int(column('st_size').get(index) or 0):
            system['memory_percent'] = min(100, round(100 * int(column('st_used').get(index) or 0) / int(column('st_size')[index]), 1))
            break
    if scalars.get('temperature'):
        system['temperature_c'] = int(scalars['temperature']) / 10
    if scalars.get('voltage'):
        system['voltage_v'] = int(scalars['voltage']) / 10
    for index, name in column('g_name').items():
        value, unit = column('g_value').get(index), column('g_unit').get(index)
        if value is None or unit is None:
            continue
        if int(unit) == 1 and 'temperature' in str(name) and system.get('temperature_c') is None:
            system['temperature_c'] = float(int(value))
        elif int(unit) == 3 and 'voltage' in str(name) and system.get('voltage_v') is None:
            system['voltage_v'] = int(value) / 10
    ports = []
    for index in sorted(set(column('descr')) | set(column('name'))):
        def get(name):
            value = column(name).get(index)
            return None if value is None else int(value)
        name = str(column('name').get(index) or '').strip() or str(column('descr').get(index) or '').strip()
        if index < 1 or not name:
            continue
        mac = column('mac').get(index)
        errors = [e for e in (get('in_err'), get('out_err')) if e is not None]
        oper = get('oper')
        ports.append({'index': index, 'name': name[:120], 'status': 'online' if oper == 1 else 'offline' if oper in (2, 6, 7) else 'unknown',
                      'physical': (get('type') or 6) in ETHERNET_TYPES and not VIRTUAL.match(name), 'mac': ':'.join(f'{b:02X}' for b in mac) if isinstance(mac, bytes) else '',
                      'speed_bps': (get('high_speed') or 0) * 1_000_000 or get('speed'),
                      'rx': get('rx64') if get('rx64') is not None else get('rx32'), 'tx': get('tx64') if get('tx64') is not None else get('tx32'),
                      'err': sum(errors) if errors else None, 'crc': get('crc')})
    return {'system': system, 'ports': ports}


# --- Impressoras: Printer-MIB (RFC 3805) e Host Resources MIB ---------------------------

PRT = '1.3.6.1.2.1.43.'
# Index lengths: hrDeviceIndex alone, or hrDeviceIndex plus the row number.
PRINTER = {'state': ('1.3.6.1.2.1.25.3.5.1.1', 1), 'errors': ('1.3.6.1.2.1.25.3.5.1.2', 1),
           'pages': (PRT + '10.2.1.4', 2), 'page_unit': (PRT + '10.2.1.3', 2),
           'colorant': (PRT + '12.1.1.4', 2),
           's_color': (PRT + '11.1.1.3', 2), 's_type': (PRT + '11.1.1.5', 2), 's_name': (PRT + '11.1.1.6', 2),
           's_max': (PRT + '11.1.1.8', 2), 's_level': (PRT + '11.1.1.9', 2),
           't_max': (PRT + '8.2.1.9', 2), 't_level': (PRT + '8.2.1.10', 2), 't_media': (PRT + '8.2.1.12', 2),
           't_name': (PRT + '8.2.1.13', 2), 't_desc': (PRT + '8.2.1.18', 2),
           'a_severity': (PRT + '18.1.1.2', 2), 'a_text': (PRT + '18.1.1.8', 2)}
PRINTER_STATES = {3: 'idle', 4: 'printing', 5: 'warmup'}
# hrPrinterDetectedErrorState: bit 0 is the most significant bit of the first octet.
PRINTER_ERRORS = ('low_paper', 'no_paper', 'low_toner', 'no_toner', 'door_open', 'jammed', 'offline', 'service',
                  'no_input_tray', 'no_output_tray', 'no_supply', 'output_near_full', 'output_full', 'input_empty', 'maintenance')
TONER_TYPES = {3, 5, 6, 21}


def printer_text(value, limit=120):
    if isinstance(value, bytes):
        try:
            value = value.decode('utf-8')
        except UnicodeDecodeError:
            value = value.decode('cp1252', 'replace')
    return re.sub(r'[\x00-\x1f\x7f]+', ' ', str(value or '')).strip()[:limit]


def printer_level(level, maximum):
    """(percentual, situação). Valores negativos são códigos da Printer-MIB, não quantidades."""
    if level is None:
        return None, 'unknown'
    level, maximum = int(level), int(maximum or 0)
    if level == -3:
        return None, 'some'  # Something remains, without a measured amount.
    if level < 0:
        return None, 'unknown'
    if level == 0:
        return 0, 'empty'
    return (min(100, round(100 * level / maximum)), 'measured') if maximum > 0 else (None, 'some')


def parse_printer(tables):
    def column(name):
        return tables.get(name, {})
    result = {'state': next((PRINTER_STATES.get(int(v), 'unknown') for _, v in sorted(column('state').items())), 'unknown')}
    bits = b''.join(v for _, v in sorted(column('errors').items())[:1] if isinstance(v, bytes))
    result['errors'] = [name for i, name in enumerate(PRINTER_ERRORS) if i // 8 < len(bits) and bits[i // 8] & (0x80 >> i % 8)]
    # Units 7 (impressions) and 8 (sheets); other units measure length or time.
    result['pages'] = next((int(v) for key, v in sorted(column('pages').items())
                            if int(v) >= 0 and int(column('page_unit').get(key) or 7) in (7, 8)), None)
    result['supplies'], result['trays'], result['alerts'] = [], [], []
    for key in sorted(set(column('s_level')) | set(column('s_name'))):
        # For waste containers the MIB defines the level as remaining space: low is always bad.
        percent, status = printer_level(column('s_level').get(key), column('s_max').get(key))
        color = column('s_color').get(key)
        result['supplies'].append({
            'name': printer_text(column('s_name').get(key)) or f'Suprimento {key[-1]}',
            'color': printer_text(column('colorant').get((key[0], int(color))), 30).lower() if color else '',
            'toner': int(column('s_type').get(key) or 0) in TONER_TYPES, 'percent': percent, 'status': status})
    for key in sorted(set(column('t_level')) | set(column('t_name'))):
        percent, status = printer_level(column('t_level').get(key), column('t_max').get(key))
        result['trays'].append({
            'name': printer_text(column('t_name').get(key)) or printer_text(column('t_desc').get(key)) or f'Bandeja {key[-1]}',
            'media': printer_text(column('t_media').get(key), 60), 'percent': percent, 'status': status})
    for key in sorted(column('a_text')):
        message = printer_text(column('a_text')[key], 200)
        if message:
            result['alerts'].append({'critical': int(column('a_severity').get(key) or 0) == 3, 'message': message})
    result['supplies'], result['trays'], result['alerts'] = result['supplies'][:40], result['trays'][:20], result['alerts'][:30]
    return result


def snmp_identity(h, device):
    credentials = device['credentials']
    if device['protocol'] == 'snmp':
        return h.CommunityData(credentials['community'], mpModel=1)
    options = {}
    if device.get('snmp_auth'):
        options.update(authKey=credentials['auth_key'], authProtocol={'MD5': h.USM_AUTH_HMAC96_MD5, 'SHA': h.USM_AUTH_HMAC96_SHA,
            'SHA256': h.USM_AUTH_HMAC192_SHA256, 'SHA512': h.USM_AUTH_HMAC384_SHA512}[device['snmp_auth']])
        if device.get('snmp_priv'):
            options.update(privKey=credentials['priv_key'], privProtocol={'DES': h.USM_PRIV_CBC56_DES, 'AES': h.USM_PRIV_CFB128_AES,
                'AES256': h.USM_PRIV_CFB256_AES}[device['snmp_priv']])
    return h.UsmUserData(device['username'], **options)


async def snmp_read(device):
    from pysnmp.hlapi.v3arch import asyncio as h
    auth = snmp_identity(h, device)
    engine = h.SnmpEngine()

    def native(value):
        if type(value).__name__ in ('Null', 'NoSuchObject', 'NoSuchInstance', 'EndOfMibView'):
            return None
        return value.asOctets() if hasattr(value, 'asOctets') else value

    async def scalars(target, names):
        error, status, _, values = await h.get_cmd(engine, auth, target, h.ContextData(),
            *[h.ObjectType(h.ObjectIdentity(oid)) for oid in names.values()], lookupMib=False)
        if error:
            raise AgentError(f'SNMP sem resposta válida (verifique IP, credencial e lista de acesso; {type(error).__name__})')
        return {} if status else dict(zip(names, (native(v[1]) for v in values)))
    try:
        # A printer waking from power saving may miss the first requests.
        patience = {'timeout': 3, 'retries': 3} if device.get('kind') == 'printer' else {'timeout': 2, 'retries': 1}
        target = await h.UdpTransportTarget.create((device['ip'], device['port']), **patience)
        base = await scalars(target, SCALARS)
        if base.get('uptime') is None:
            raise AgentError('SNMP respondeu sem permissão de leitura')
        description = (base.get('descr') or b'').decode('utf-8', 'replace')
        base['descr'] = description
        mikrotik = 'routeros' in description.lower()
        if mikrotik:
            base.update(await scalars(target, MIKROTIK))
        tables = {}
        for name, oid in COLUMNS.items():
            if name.startswith('g_') and not mikrotik or name in ('rx32', 'tx32') and tables.get('rx64'):
                continue
            rows, prefix = {}, oid + '.'
            async for error, status, _, values in h.bulk_walk_cmd(engine, auth, target, h.ContextData(), 0, 25,
                    h.ObjectType(h.ObjectIdentity(oid)), lexicographicMode=False, lookupMib=False, maxRows=512):
                if error:
                    raise AgentError('SNMP parou de responder durante a leitura')
                if status:
                    break
                for key, value in values:
                    key, value = str(key), native(value)
                    suffix = key[len(prefix):]
                    if key.startswith(prefix) and suffix.isdigit() and value is not None:
                        rows[int(suffix)] = value.decode('utf-8', 'replace') if isinstance(value, bytes) and name != 'mac' else str(value) if name == 'st_type' else value
            tables[name] = rows
        data = parse_snmp(base, tables)
        if device.get('kind') == 'printer':
            printer = {}
            for name, (oid, size) in PRINTER.items():
                rows, prefix = {}, oid + '.'
                async for error, status, _, values in h.bulk_walk_cmd(engine, auth, target, h.ContextData(), 0, 10,
                        h.ObjectType(h.ObjectIdentity(oid)), lexicographicMode=False, lookupMib=False, maxRows=100):
                    if error:
                        raise AgentError('SNMP parou de responder durante a leitura da impressora')
                    if status:
                        break
                    for key, value in values:
                        key, value = str(key), native(value)
                        parts = key[len(prefix):].split('.') if key.startswith(prefix) else []
                        if len(parts) == size and value is not None:
                            rows[tuple(map(int, parts))] = value
                printer[name] = rows
            if any(printer.values()):
                data['printer'] = parse_printer(printer)
        return data
    finally:
        engine.close_dispatcher()


def collect_snmp(device):
    try:
        return asyncio.run(asyncio.wait_for(snmp_read(device), 45))
    except AgentError:
        raise
    except Exception as error:
        # Library errors may include the community or keys in their text.
        raise AgentError(f'Falha na consulta SNMP ({type(error).__name__})') from None


# --- Tabela de MACs dos switches (BRIDGE-MIB e Q-BRIDGE-MIB) ----------------------------

FDB_VLAN, FDB, FDB_PORT = '1.3.6.1.2.1.17.7.1.2.2.1.2', '1.3.6.1.2.1.17.4.3.1.2', '1.3.6.1.2.1.17.1.4.1.2'


def parse_mac_table(rows, bridge_ports):
    """{MAC: ifIndex}. O MAC são os seis últimos números do índice; porta 0 é desconhecida."""
    found = {}
    for suffix, port in rows.items():
        if len(suffix) >= 6 and int(port) > 0 and all(0 <= b <= 255 for b in suffix[-6:]):
            found[':'.join(f'{b:02X}' for b in suffix[-6:])] = int(bridge_ports.get((int(port),), port))
    return found


async def mac_table_read(device):
    from pysnmp.hlapi.v3arch import asyncio as h
    auth, engine = snmp_identity(h, device), h.SnmpEngine()
    try:
        target = await h.UdpTransportTarget.create((device['ip'], device['port']), timeout=3, retries=2)

        async def walk(oid):
            rows, prefix = {}, oid + '.'
            async for error, status, _, values in h.bulk_walk_cmd(engine, auth, target, h.ContextData(), 0, 25,
                    h.ObjectType(h.ObjectIdentity(oid)), lexicographicMode=False, lookupMib=False, maxRows=8000):
                if error:
                    raise AgentError('SNMP não respondeu à leitura da tabela de MACs')
                if status:
                    break
                for key, value in values:
                    key = str(key)
                    if key.startswith(prefix) and hasattr(value, '__int__') and not hasattr(value, 'asOctets'):
                        rows[tuple(map(int, key[len(prefix):].split('.')))] = int(value)
            return rows
        ports = await walk(FDB_PORT)
        return parse_mac_table(await walk(FDB_VLAN) or await walk(FDB), ports)
    finally:
        engine.close_dispatcher()


def collect_mac_table(device):
    try:
        return asyncio.run(asyncio.wait_for(mac_table_read(device), 40))
    except AgentError:
        raise
    except Exception as error:
        raise AgentError(f'Falha na leitura da tabela de MACs ({type(error).__name__})') from None


# --- Coleta ---------------------------------------------------------------------------

class Collector:
    def __init__(self, config, store):
        self.config, self.store = config, store
        self.discovered = {}
        self.counters = {}

    def rates(self, device_id, ports, at):
        """Converte contadores em taxa e novos erros; reinício do contador não gera pico falso."""
        previous, current, rows = self.counters.get(device_id, {}), {}, []
        for port in ports:
            old = previous.get(port['index'])
            row = {k: port[k] for k in ('index', 'name', 'status', 'physical', 'mac', 'speed_bps')}
            elapsed = at - old['at'] if old else 0
            for source, target in (('rx', 'rx_bps'), ('tx', 'tx_bps')):
                valid = old and elapsed > 0 and port[source] is not None and old[source] is not None and port[source] >= old[source]
                row[target] = int((port[source] - old[source]) * 8 / elapsed) if valid else None
            for source, target in (('err', 'errors'), ('crc', 'crc_errors')):
                valid = old and port[source] is not None and old[source] is not None and port[source] >= old[source]
                row[target] = port[source] - old[source] if valid else 0
            # The interface error counter already includes CRC errors.
            row['errors'] = max(0, row['errors'] - row['crc_errors'])
            current[port['index']] = {'at': at, **{k: port[k] for k in ('rx', 'tx', 'err', 'crc')}}
            rows.append(row)
        self.counters[device_id] = current
        return rows

    def probe(self, device, collected_at):
        checks = {'web': None, 'management': None, 'error': '', **ping(device['ip'], self.config['PING_COUNT'])}
        sample = {'event_id': str(uuid.uuid4()), 'device_id': device['id'], 'collected_at': collected_at, 'checks': checks}
        if device.get('web_port'):
            checks['web'] = check_web(device['ip'], device['web_port'], device.get('web_https'))
        if device['protocol'] not in ('snmp', 'snmpv3', 'ros_api'):
            return sample
        needed = list(NEEDS[device['protocol']])
        if device['protocol'] == 'snmpv3':
            needed = [name for name, option in (('auth_key', 'snmp_auth'), ('priv_key', 'snmp_priv')) if device.get(option)]
        if any(not device['credentials'].get(name) for name in needed):
            checks['error'] = 'Credencial de leitura não informada'
            return sample
        key = f'log:{device["id"]}'
        if device['protocol'] == 'ros_api' or device.get('kind') == 'switch':
            device = {**device, 'discover': time.monotonic() >= self.discovered.get(device['id'], 0)}
        try:
            data = collect_routeros(device, self.store.get(key)) if device['protocol'] == 'ros_api' else collect_snmp(device)
        except AgentError as error:
            checks['management'], checks['error'] = False, redactor.clean(str(error))[:200]
            return sample
        checks['management'] = True
        sample['system'] = data['system']
        sample['interfaces'] = self.rates(device['id'], data['ports'][:512], time.monotonic())
        if device.get('discover'):
            sample['hosts'] = data.get('hosts', [])
            macs = data.get('macs')
            if macs is None:
                names = {port['index']: port['name'] for port in data['ports']}
                try:
                    macs = {mac: names.get(index, f'porta {index}') for mac, index in collect_mac_table(device).items()}
                except AgentError as error:
                    # Monitoring goes on; only the origin of each device stays unknown.
                    log.warning('Equipamento %s: %s', device['id'], error)
            if macs is not None:
                sample['macs'] = [{'mac': mac, 'port': port[:120]} for mac, port in macs.items() if port][:3000]
            self.discovered[device['id']] = time.monotonic() + DISCOVER_SECONDS
        for key in ('dhcp', 'printer', 'wan', 'present'):
            if key in data:
                sample[key] = data[key]
        if data.get('logs'):
            sample['logs'] = [{'at': collected_at, 'topics': e['topics'][:80], 'message': redactor.clean(e['message'])[:250]} for e in data['logs']]
        if data.get('last_log') is not None:
            self.store.set(key, data['last_log'])
        return sample


def all_failed(samples):
    return len(samples) > 1 and not any(s['checks'][k] for s in samples for k in ('icmp', 'web', 'management'))


def mark_isolated(samples, error='Computador do agente sem rede; estado dos equipamentos desconhecido'):
    """Tudo mudo e sem GesTi: provável falha do próprio computador, não dos equipamentos."""
    for sample in samples:
        sample['checks'].update(icmp=None, web=None, management=None, latency_ms=None, packet_loss=None, error=error)


class Agent:
    def __init__(self, config):
        self.config = config
        redactor.add(config['GESTI_TOKEN'], *[v for k, v in config.items() if k.startswith('DEVICE_')])
        self.store, self.server = Store(config['AGENT_DB']), Server(config)
        self.collector = Collector(config, self.store)
        self.devices, self.due, self.refreshed = [], {}, None
        self.offset = timedelta(0)
        self.stop, self.wake = threading.Event(), threading.Event()

    def refresh(self):
        """Busca o inventário. As credenciais ficam somente na memória do processo."""
        self.refreshed = time.monotonic()
        try:
            data = self.fetch_devices()
        except AgentError as error:
            log.warning('Inventário não atualizado: %s', error)
            if not self.devices:
                self.devices = [self.prepare(d) for d in self.store.get('devices', [])]
            return False
        offset = datetime.fromisoformat(data['server_time']) - datetime.now(timezone.utc)
        self.offset = offset if abs(offset) > timedelta(seconds=5) else timedelta(0)
        if self.offset:
            log.warning('Relógio deste computador difere do servidor em %.0f s; horários corrigidos no envio', offset.total_seconds())
        rows = [d for d in data['devices'] if d['enabled'] and d['collection_mode'] == 'agent' and d['protocol'] != 'none' and d['ip']]
        self.store.set('devices', [{k: v for k, v in d.items() if k != 'credentials'} for d in rows])
        self.devices = [self.prepare(d) for d in rows]
        for device in self.devices:
            if device.get('credentials_error'):
                log.warning('%s: %s', device['name'], device['credentials_error'])
        return True

    def fetch_devices(self):
        try:
            return self.server.call('/api/v1/netcontrol/devices/?credentials=1')
        except AgentError as error:
            if getattr(error, 'code', None) != 403:
                raise
            return self.server.call('/api/v1/netcontrol/devices/')

    def prepare(self, device):
        local = {name: self.config[key] for name in CREDENTIALS if self.config.get(key := f'DEVICE_{device["id"]}_{name.upper()}')}
        credentials = {**device.get('credentials', {}), **local}
        redactor.add(*credentials.values())
        username = self.config.get(f'DEVICE_{device["id"]}_USERNAME') or device.get('username', '')
        return {**device, 'credentials': credentials, 'username': username}

    def now(self):
        return (datetime.now(timezone.utc) + self.offset).isoformat()

    def collect(self, devices):
        with ThreadPoolExecutor(max_workers=self.config['WORKERS']) as pool:
            futures = [(d, pool.submit(self.collector.probe, d, self.now())) for d in devices]
            samples = []
            for device, future in futures:
                try:
                    samples.append(future.result())
                except Exception as error:
                    log.error('%s: coleta interrompida (%s)', device['name'], type(error).__name__)
        if all_failed(samples) and not self.reachable():
            mark_isolated(samples)
        return samples

    def reachable(self):
        host = urllib.parse.urlparse(self.server.url)
        try:
            socket.create_connection((host.hostname, host.port or (443 if host.scheme == 'https' else 80)), timeout=5).close()
            return True
        except OSError:
            return False

    def send(self):
        """Envia a fila em ordem. Só remove o que o servidor confirmou ou recusou em definitivo."""
        limit = BATCH
        while batch := self.store.batch(limit):
            try:
                result = self.server.call('/api/v1/netcontrol/ingest/', {
                    'agent': {'version': VERSION, 'hostname': socket.gethostname()[:100], 'queue_depth': max(0, self.store.depth() - len(batch))},
                    'samples': [payload for _, payload in batch]})
            except AgentError as error:
                if getattr(error, 'code', None) == 413 and len(batch) > 1:
                    limit = max(1, len(batch) // 2)
                    continue
                raise
            done = {*result.get('accepted', []), *result.get('duplicates', []), *(r['event_id'] for r in result.get('rejected', []))}
            for item in result.get('rejected', []):
                log.warning('Coleta %s recusada pelo servidor: %s', item['event_id'], item.get('error'))
            confirmed = [event_id for event_id, _ in batch if event_id in done]
            if not confirmed:
                raise AgentError('GesTi não confirmou nenhuma coleta do lote')
            self.store.remove(confirmed)

    def sender(self):
        delay = 5
        while not self.stop.is_set():
            self.wake.wait(60)
            self.wake.clear()
            try:
                self.send()
                delay = 5
            except AgentError as error:
                log.warning('%s; %s coleta(s) guardada(s), nova tentativa em %s s', error, self.store.depth(), delay)
                self.stop.wait(delay)
                delay = min(300, delay * 2)
                self.wake.set()
            except Exception as error:
                log.error('Envio interrompido (%s)', type(error).__name__)
                self.stop.wait(60)

    def tick(self):
        if self.refreshed is None or time.monotonic() - self.refreshed >= self.config['CONFIG_REFRESH_SECONDS']:
            self.refresh()
            expired = self.store.expire(self.config['QUEUE_DAYS'])
            if expired:
                log.warning('%s coleta(s) descartada(s) após %s dias sem envio', expired, self.config['QUEUE_DAYS'])
        now = time.monotonic()
        ready = [d for d in self.devices if self.due.get(d['id'], 0) <= now]
        if not ready:
            return
        for device in ready:
            self.due[device['id']] = now + device['expected_interval']
        self.store.add(self.collect(ready))
        self.wake.set()

    def run(self):
        log.info('Agente %s iniciado; %s coleta(s) na fila', VERSION, self.store.depth())
        thread = threading.Thread(target=self.sender, daemon=True)
        thread.start()
        self.wake.set()
        try:
            while True:
                try:
                    self.tick()
                except Exception as error:
                    log.error('Ciclo de coleta interrompido (%s)', type(error).__name__)
                time.sleep(1)
        except KeyboardInterrupt:
            log.info('Encerrando; a fila permanece guardada')
        finally:
            self.stop.set()
            self.wake.set()
            thread.join(5)


def single_instance(path):
    """Dois agentes sobre a mesma fila duplicariam coletas."""
    handle = open(str(path) + '.lock', 'a+')
    try:
        if platform.system() == 'Windows':
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise AgentError('O agente já está em execução neste computador.') from None
    return handle


def check(agent):
    if not agent.refresh():
        return 1
    print(f'Conexão com o GesTi confirmada. {len(agent.devices)} equipamento(s) para este agente.')
    for sample in agent.collect(agent.devices):
        device = next(d for d in agent.devices if d['id'] == sample['device_id'])
        checks = sample['checks']
        words = {True: 'ok', False: 'falhou', None: 'não verificado'}
        print(f'- {device["name"]} ({device["ip"]}): ping {words[checks["icmp"]]}, página {words[checks["web"]]}, '
              f'gerência {words[checks["management"]]}, {len(sample.get("interfaces", []))} interface(s). {checks["error"]}'.rstrip())
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description='Agente coletor local do GesTi (NetControl)')
    parser.add_argument('--config', default=str(base_dir() / 'config.env'))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true', help='testa a conexão e uma coleta, sem enviar')
    mode.add_argument('--once', action='store_true', help='coleta e envia uma vez')
    options = parser.parse_args(argv)
    try:
        config = load_config(options.config)
        setup_log(config['AGENT_LOG'])
        lock = single_instance(config['AGENT_DB'])  # noqa: F841 - kept open while running
        agent = Agent(config)
        if options.check:
            return check(agent)
        if options.once:
            agent.tick()
            agent.send()
            return 0
        agent.run()
        return 0
    except AgentError as error:
        print(f'Erro: {redactor.clean(str(error))}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
