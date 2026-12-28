#!/usr/bin/env python3
"""Agente de servidor do GesTi para Linux (Python 3.8+, sem dependências).

Envia CPU, memória e discos uma vez por minuto, por HTTPS. Não recebe comandos.
  sudo python3 gesti_servidor.py --instalar --url https://endereco-do-gesti
  sudo python3 gesti_servidor.py --remover
"""
import argparse
import getpass
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

VERSION = '1.0.0'
FOLDER = Path('/opt/gesti-servidor')
UNIT = Path('/etc/systemd/system/gesti-servidor.service')
REAL = {'ext2', 'ext3', 'ext4', 'xfs', 'btrfs', 'zfs', 'jfs', 'reiserfs', 'vfat', 'ntfs', 'ntfs3', 'fuseblk'}
SERVICE = """[Unit]
Description=GesTi - agente do servidor
After=network-online.target
Wants=network-online.target

[Service]
ExecStart=/usr/bin/env python3 {folder}/gesti_servidor.py
Restart=always
RestartSec=30
NoNewPrivileges=true
ProtectHome=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
"""


def cpu_times():
    values = [int(v) for v in Path('/proc/stat').read_text().splitlines()[0].split()[1:9]]
    return sum(values), values[3] + values[4]


def cpu_percent(seconds=2):
    total, idle = cpu_times()
    time.sleep(seconds)
    total2, idle2 = cpu_times()
    return round(100 * (1 - (idle2 - idle) / (total2 - total)), 1) if total2 > total else None


def disks():
    found, seen = [], set()
    for line in Path('/proc/mounts').read_text().splitlines():
        device, mount, kind = line.split()[:3]
        if kind not in REAL or device in seen or mount.startswith(('/snap/', '/var/lib/docker/')):
            continue
        seen.add(device)
        mount = mount.replace('\\040', ' ')
        try:
            usage = shutil.disk_usage(mount)
        except OSError:
            continue
        if usage.total:
            found.append({'name': mount[:60], 'total': usage.total, 'free': usage.free})
    return found[:30]


def read():
    memory = {k: int(v) for k, v in re.findall(r'(\w+):\s+(\d+)', Path('/proc/meminfo').read_text())}
    release = Path('/etc/os-release')
    name = re.search(r'PRETTY_NAME="?([^"\n]+)', release.read_text()) if release.exists() else None
    return {'version': VERSION, 'hostname': platform.node(), 'os': name.group(1) if name else platform.platform(), 'cpu_percent': cpu_percent(),
            'memory_percent': round(100 * (1 - memory['MemAvailable'] / memory['MemTotal']), 1),
            'uptime_seconds': int(float(Path('/proc/uptime').read_text().split()[0])), 'disks': disks()}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # The token must not follow a redirect to another host.


def send(url, token):
    request = urllib.request.Request(f'{url}/api/v1/netcontrol/host/', json.dumps(read()).encode(),
                                     {'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'})
    with urllib.request.build_opener(NoRedirect).open(request, timeout=30) as response:
        response.read()


def install(url):
    url = url.rstrip('/')
    if not re.match(r'https://|http://127\.0\.0\.1(:\d+)?$', url):
        sys.exit('Informe --url com https://')
    token = os.environ.get('GESTI_TOKEN') or getpass.getpass('Cole o token mostrado no GesTi: ').strip()
    send(url, token)
    FOLDER.mkdir(mode=0o700, exist_ok=True)
    config = FOLDER / 'config.json'
    config.touch(mode=0o600)
    config.write_text(json.dumps({'url': url, 'token': token}))
    shutil.copyfile(__file__, FOLDER / 'gesti_servidor.py')
    UNIT.write_text(SERVICE.format(folder=FOLDER))
    subprocess.run(['systemctl', 'daemon-reload'], check=True)
    subprocess.run(['systemctl', 'enable', '--now', 'gesti-servidor'], check=True)
    print('Agente instalado. O primeiro envio foi aceito pelo GesTi.')


def remove():
    subprocess.run(['systemctl', 'disable', '--now', 'gesti-servidor'], check=False)
    UNIT.unlink(missing_ok=True)
    shutil.rmtree(FOLDER, ignore_errors=True)
    print('Agente removido.')


def main():
    parser = argparse.ArgumentParser(description='Agente de servidor do GesTi')
    parser.add_argument('--instalar', action='store_true')
    parser.add_argument('--remover', action='store_true')
    parser.add_argument('--url', default='')
    options = parser.parse_args()
    if options.instalar:
        return install(options.url)
    if options.remover:
        return remove()
    config = json.loads((FOLDER / 'config.json').read_text())
    while True:
        started = time.monotonic()
        try:
            send(config['url'], config['token'])
        except (OSError, ValueError) as error:
            print(f'Envio não concluído ({type(error).__name__})', flush=True)
        time.sleep(max(5, 60 - (time.monotonic() - started)))


if __name__ == '__main__':
    main()
