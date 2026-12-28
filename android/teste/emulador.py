"""Percorre o aplicativo no emulador: login, abas, bloqueio de outras áreas e notificação."""
import re
import subprocess
import sys
import time
from pathlib import Path

PACKAGE = 'br.com.shoppingcarpina.gestirede.teste'
OUT = Path(sys.argv[1])


def adb(*args, binary=False):
    result = subprocess.run(['adb', *args], capture_output=True, timeout=90)
    return result.stdout if binary else result.stdout.decode('utf-8', 'replace')


def screen(name):
    (OUT / f'{name}.png').write_bytes(adb('exec-out', 'screencap', '-p', binary=True))


def nodes():
    adb('shell', 'uiautomator', 'dump', '/sdcard/ui.xml')
    return re.findall(r'<node [^>]+>', adb('shell', 'cat', '/sdcard/ui.xml'))


def find(pattern, seconds=60):
    limit = time.time() + seconds
    while time.time() < limit:
        for node in nodes():
            if re.search(pattern, node):
                x1, y1, x2, y2 = map(int, re.search(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', node).groups())
                if x2 > x1 and y2 > y1:
                    return (x1 + x2) // 2, (y1 + y2) // 2
        time.sleep(2)
    screen('falha')
    raise SystemExit(f'Não encontrado na tela: {pattern}')


def tap(pattern, seconds=60):
    x, y = find(pattern, seconds)
    adb('shell', 'input', 'tap', str(x), str(y))


adb('shell', 'settings', 'put', 'global', 'hide_error_dialogs', '1')  # The emulator's own launcher may stall.
adb('shell', 'am', 'broadcast', '-a', 'android.intent.action.CLOSE_SYSTEM_DIALOGS')
adb('shell', 'pm', 'grant', PACKAGE, 'android.permission.POST_NOTIFICATIONS')
adb('shell', 'am', 'start', '-n', f'{PACKAGE}/br.com.shoppingcarpina.gestirede.MainActivity')
tap('resource-id="id_username"', 120)
time.sleep(1)
adb('shell', 'input', 'text', 'teste')
adb('shell', 'input', 'keyevent', '61')
adb('shell', 'input', 'text', 'senha-de-teste')
screen('1-login')
adb('shell', 'input', 'keyevent', '66')
find('text="Descobrir"')
find('Impressora do financeiro')
screen('2-painel')
tap('text="Aparelhos"')
find('Equipamentos de rede')
screen('3-aparelhos')
tap('text="Descobrir"')
find('Descobrir aparelhos')
screen('4-descobrir')
tap('text="Mapa"')
find('Conexões de rede')
screen('5-mapa')
adb('shell', 'input', 'keyevent', '3')
time.sleep(3)
print(adb('shell', 'cmd', 'jobscheduler', 'run', '-f', PACKAGE, '1'))
for _ in range(15):
    time.sleep(2)
    if 'Precisa de atenção' in adb('shell', 'dumpsys', 'notification', '--noredact'):
        break
else:
    raise SystemExit('A notificação não apareceu')
adb('shell', 'cmd', 'statusbar', 'expand-notifications')
time.sleep(2)
screen('6-notificacao')
print('Aplicativo aprovado no emulador')
