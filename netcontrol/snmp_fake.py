"""Equipamento SNMP v2c mínimo para testar a biblioteca real, sem rede externa."""
import socket
import threading


def length(n):
    if n < 128:
        return bytes([n])
    raw = n.to_bytes((n.bit_length() + 7) // 8, 'big')
    return bytes([0x80 | len(raw)]) + raw


def tlv(tag, body):
    return bytes([tag]) + length(len(body)) + body


def integer(value):
    return tlv(2, value.to_bytes(value.bit_length() // 8 + 1, 'big', signed=True))


def oid(parts):
    out = bytes([parts[0] * 40 + parts[1]])
    for number in parts[2:]:
        chunk = [number & 127]
        while number := number >> 7:
            chunk.append(number & 127 | 128)
        out += bytes(reversed(chunk))
    return tlv(6, out)


def read(data, at):
    tag, size, at = data[at], data[at + 1], at + 2
    if size & 128:
        count = size & 127
        size, at = int.from_bytes(data[at:at + count], 'big'), at + count
    return tag, data[at:at + size], at + size


def decode(data):
    parts, number = [data[0] // 40, data[0] % 40], 0
    for byte in data[1:]:
        number = number << 7 | byte & 127
        if not byte & 128:
            parts.append(number)
            number = 0
    return tuple(parts)


class FakeDevice(threading.Thread):
    """Responde GET e GETBULK com os valores de `tree` ({oid: int ou bytes})."""
    def __init__(self, tree, community=b'leitura'):
        super().__init__(daemon=True)
        self.rows = sorted((tuple(map(int, key.split('.'))), tlv(4, value) if isinstance(value, bytes) else integer(value)) for key, value in tree.items())
        self.community = community
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.socket.bind(('127.0.0.1', 0))
        self.port = self.socket.getsockname()[1]
        self.start()

    def run(self):
        while True:
            try:
                data, sender = self.socket.recvfrom(65535)
            except OSError:
                return
            _, message, _ = read(data, 0)
            _, version, at = read(message, 0)
            _, community, at = read(message, at)
            kind, pdu, _ = read(message, at)
            if community != self.community:
                continue
            _, request, at = read(pdu, 0)
            _, _, at = read(pdu, at)
            _, repetitions, at = read(pdu, at)
            _, names, _ = read(pdu, at)
            at, answer = 0, []
            while at < len(names):
                _, item, at = read(names, at)
                name = decode(read(item, 0)[1])
                if kind == 0xA0:
                    answer.append((name, dict(self.rows).get(name, b'\x80\x00')))
                else:
                    answer += [r for r in self.rows if r[0] > name][:int.from_bytes(repetitions, 'big')] or [(name, b'\x82\x00')]
            body = tlv(2, request) + integer(0) + integer(0) + tlv(48, b''.join(tlv(48, oid(k) + v) for k, v in answer))
            self.socket.sendto(tlv(48, tlv(2, version) + tlv(4, community) + tlv(0xA2, body)), sender)
