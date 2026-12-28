"""Área de Trabalho Remota (RDP): confirma que o serviço atende, sem abrir sessão nem usar senha."""
import ipaddress
import socket
import time

# X.224 connection request offering TLS and NLA: the first packet of any RDP client.
REQUEST = bytes.fromhex('030000130ee000000000000100080003000000')
# Public resolvers that accept TCP 443; only the connection is opened.
INTERNET = (('1.1.1.1', 443), ('8.8.8.8', 443))


def is_public(ip):
    address = ipaddress.ip_address(ip)
    return address.is_global and not address.is_multicast


def check(ip, port, timeout=5):
    """Devolve (atende, latência em ms, motivo da falha)."""
    try:
        started = time.monotonic()
        with socket.create_connection((ip, port), timeout=timeout) as connection:
            latency = round((time.monotonic() - started) * 1000, 2)
            connection.settimeout(timeout)
            connection.sendall(REQUEST)
            answer = b''
            while len(answer) < 6 and (chunk := connection.recv(64)):
                answer += chunk
    except ConnectionRefusedError:
        return False, None, f'Conexão recusada na porta {port}: a Área de Trabalho Remota está parada ou bloqueada'
    except TimeoutError:
        return False, None, f'A porta {port} não respondeu: servidor fora do ar ou firewall bloqueando'
    except OSError as error:
        return False, None, f'Falha ao conectar na porta {port} ({type(error).__name__})'
    if len(answer) >= 6 and answer[0] == 3 and answer[5] & 0xF0 == 0xD0:
        return True, latency, ''
    return False, None, f'A porta {port} abriu, mas a Área de Trabalho Remota não respondeu'


def port_open(ip, port, timeout=3):
    try:
        socket.create_connection((ip, port), timeout=timeout).close()
        return True
    except OSError:
        return False


def internet(timeout=3):
    for address in INTERNET:
        try:
            socket.create_connection(address, timeout=timeout).close()
            return True
        except OSError:
            continue
    return False
