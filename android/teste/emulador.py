"""Percorre o aplicativo no emulador: login, abas, bloqueio de outras áreas e notificação.

A página é comandada pelo canal de depuração do WebView, aberto só na versão de teste.
"""
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import websocket

PACKAGE = 'br.com.shoppingcarpina.gestirede.teste'
OUT = Path(sys.argv[1])


def adb(*args, binary=False):
    result = subprocess.run(['adb', *args], capture_output=True, timeout=90)
    return result.stdout if binary else result.stdout.decode('utf-8', 'replace').strip()


def screen(name):
    time.sleep(1.5)
    (OUT / f'{name}.png').write_bytes(adb('exec-out', 'screencap', '-p', binary=True))


def run(script):
    """Executa na página atual; o endereço muda a cada navegação."""
    pages = json.load(urllib.request.urlopen('http://127.0.0.1:9333/json', timeout=10))
    page = next(p for p in pages if p['type'] == 'page')
    connection = websocket.create_connection(page['webSocketDebuggerUrl'], timeout=20, suppress_origin=True)
    try:
        connection.send(json.dumps({'id': 1, 'method': 'Runtime.evaluate', 'params': {'expression': script, 'returnByValue': True}}))
        while (answer := json.loads(connection.recv())).get('id') != 1:
            pass
        return answer['result'].get('result', {}).get('value')
    finally:
        connection.close()


def wait(condition, seconds=60):
    limit, last = time.time() + seconds, ''
    while time.time() < limit:
        try:
            if run(f'document.readyState==="complete"&&!!({condition})'):
                return
        except Exception as error:
            last = repr(error)
        time.sleep(1)
    screen('falha')
    raise SystemExit(f'Condição não atendida: {condition} {last}')


def tab(path, text):
    run(f'document.querySelector(\'.app-tabs a[href="{path}"]\').click()')
    wait(f'location.pathname==="{path}"&&document.querySelector("h1").textContent.includes("{text}")')


adb('shell', 'settings', 'put', 'global', 'hide_error_dialogs', '1')  # The emulator's own launcher may stall.
adb('shell', 'pm', 'grant', PACKAGE, 'android.permission.POST_NOTIFICATIONS')
adb('shell', 'am', 'start', '-n', f'{PACKAGE}/br.com.shoppingcarpina.gestirede.MainActivity')
for _ in range(60):
    process = adb('shell', 'pidof', PACKAGE)
    if process and f'webview_devtools_remote_{process}' in adb('shell', 'cat', '/proc/net/unix'):
        break
    time.sleep(2)
adb('forward', 'tcp:9333', f'localabstract:webview_devtools_remote_{process}')
wait('document.querySelector("#id_username")', 120)
screen('1-login')
run('document.querySelector("#id_username").value="teste";document.querySelector("#id_password").value="senha-de-teste";document.querySelector("form.login-form button").click()')
wait('location.pathname==="/netcontrol/"&&document.querySelector(".net-card")')
wait('!document.querySelector(".gesti-sidebar")')
screen('2-painel')
tab('/netcontrol/devices/', 'Equipamentos')
tab('/netcontrol/discovery/', 'Descobrir')
screen('3-descobrir')
tab('/netcontrol/links/', 'Conexões')
tab('/netcontrol/reports/', 'rede')
run('location.href="/users/"')
wait('location.pathname==="/netcontrol/"')
print('Outras áreas do GesTi não abrem no aplicativo')
adb('shell', 'input', 'keyevent', '3')
time.sleep(3)
print(adb('shell', 'cmd', 'jobscheduler', 'run', '-f', PACKAGE, '1'))
for _ in range(20):
    time.sleep(2)
    if 'Precisa de atenção' in adb('shell', 'dumpsys', 'notification', '--noredact'):
        break
else:
    screen('falha')
    raise SystemExit('A notificação não apareceu')
adb('shell', 'cmd', 'statusbar', 'expand-notifications')
screen('4-notificacao')
print('Aplicativo aprovado no emulador')
