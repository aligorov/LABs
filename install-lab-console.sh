#!/usr/bin/env bash
set -euo pipefail

if [[ "${1:-}" == --help ]]; then
  echo 'Установка приветствия MikroTik Lab. Запускайте от root внутри контейнера.'
  echo '  bash install-lab-console.sh [--install-only]'
  exit 0
fi
if (( $# > 1 )) || [[ $# == 1 && "$1" != --install-only ]]; then
  echo 'Допустимый параметр: --install-only' >&2
  exit 2
fi
if (( EUID != 0 )); then
  echo 'Запустите установщик от root внутри контейнера MikroTik Lab.' >&2
  exit 1
fi
if [[ ! -x /usr/bin/python3 ]]; then
  echo 'Для lab-status нужен Python 3 из контейнера MikroTik Lab.' >&2
  exit 1
fi

scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT

cat > "$scratch/lab-status" <<'PY'
#!/usr/bin/python3
import contextlib
import ipaddress
import json
from pathlib import Path
import pwd
import sqlite3
import subprocess
import sys
from urllib.error import HTTPError
from urllib.request import ProxyHandler, build_opener


UNIT = 'mikrotik-lab-web.service'


def command(*argv):
    try:
        return subprocess.run(argv, text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=1, check=False).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ''


def settings():
    service_account = command('systemctl', 'show', UNIT, '--property=User', '--value') or 'lab'
    try:
        state = Path(pwd.getpwnam(service_account).pw_dir) / '.local/share/mikrotik-lab-web/lab.db'
        with contextlib.closing(sqlite3.connect(state.as_uri() + '?mode=ro', uri=True, timeout=0.3)) as db:
            row = db.execute("SELECT value FROM lab_state WHERE key = 'web'").fetchone()
        options = json.loads(row[0]) if row else {}
        bind = ipaddress.IPv4Address(options['bind'])
        port = int(options['port'])
        if 1 <= port <= 65535:
            return str(bind), port
    except (KeyError, TypeError, ValueError, sqlite3.Error):
        pass
    return '0.0.0.0', 8088


def addresses():
    try:
        interfaces = json.loads(command('ip', '-j', '-4', 'address', 'show', 'up', 'scope', 'global'))
    except ValueError:
        return []
    return list(dict.fromkeys(
        entry['local'] for device in interfaces for entry in device.get('addr_info', []) if entry.get('local')
    ))


def check_panel(url):
    client = build_opener(ProxyHandler({}))
    try:
        with client.open(url + '/api/health', timeout=1) as response:
            health = json.load(response)
        if health.get('ok'):
            panel = 'готова · создайте администратора в браузере' if health.get('setupRequired') else 'готова'
            gateway = {True: 'готов', False: 'офлайн'}.get(health.get('gatewayReady'), 'не проверен')
            return panel, gateway
        return 'нет ответа', 'не проверен'
    except HTTPError as exc:
        if exc.code != 404:
            return 'нет ответа', 'не проверен'
    except (OSError, AttributeError, ValueError):
        return 'нет ответа', 'не проверен'

    try:
        with client.open(url + '/api/models', timeout=1) as response:
            model_count = len(json.load(response)['models'])
    except (OSError, KeyError, TypeError, ValueError):
        return 'нет ответа', 'не проверен'
    try:
        with client.open(url + '/api/mcp', timeout=1) as response:
            gateway = json.load(response)
        gateway_status = (f'готов, инструментов: {gateway.get("gatewayToolsCount", 0)}'
                          if gateway.get('gatewayReady') else 'офлайн')
    except (OSError, ValueError):
        gateway_status = 'нет ответа'
    return f'готова, моделей: {model_count}', gateway_status


def main():
    bind, port = settings()
    ips = addresses()
    state = command('systemctl', 'is-active', UNIT)
    local_host = '127.0.0.1' if bind == '0.0.0.0' else bind
    panel, gateway = 'не проверялась', 'не проверен'
    if state == 'active' and (local_host.startswith('127.') or local_host in ips):
        panel, gateway = check_panel(f'http://{local_host}:{port}')

    title = 'MikroTik Lab'
    if sys.stdout.isatty():
        title = f'\033[1;36m{title}\033[0m'
    print(f'\n  {title}')
    print('  ────────────────────────────────────────')
    targets = ips if bind == '0.0.0.0' else [bind] if bind in ips else []
    if targets:
        for host in targets:
            print(f'  Откройте в браузере  http://{host}:{port}')
    elif local_host.startswith('127.') and bind != '0.0.0.0':
        print(f'  Панель привязана к loopback  http://{local_host}:{port}')
    elif not ips:
        print('  IPv4 ещё не назначен. Проверьте сеть CT и DHCP.')
    else:
        print(f'  Адрес панели {bind} отсутствует на интерфейсах CT.')

    state_names = {'active': 'запущен', 'activating': 'запускается', 'inactive': 'остановлен', 'failed': 'ошибка'}
    try:
        manifest = json.loads(Path('/opt/mikrotik-lab-web/build.json').read_text())
        print(f'  Версия приложения  {manifest["revision"][:12]}')
        if manifest.get('gatewaySha256'):
            print(f'  Gateway SHA-256    {manifest["gatewaySha256"][:12]}…')
    except (KeyError, ValueError, TypeError, OSError):
        pass
    print(f'  Сервис             {state_names.get(state, state or "статус недоступен")}')
    print(f'  Веб-панель         {panel}')
    print(f'  MCP Gateway        {gateway}')
    print('  QEMU               ' + ('устройство KVM подключено' if Path('/dev/kvm').is_char_device()
                                       else 'программная эмуляция TCG'))
    print('  Тестовые ПК        ' + ('устройство TUN подключено' if Path('/dev/net/tun').is_char_device()
                                       else 'подключите /dev/net/tun в Proxmox'))
    print('\n  Первый роутер')
    print('  1. Откройте «Прошивки» и загрузите образ RouterOS CHR.')
    print('  2. Добавьте MikroTik CHR на холст.')
    print('  3. Запустите узел. Его консоль откроется из карточки.')
    print('\n  lab-status  ·  journalctl -u mikrotik-lab-web -n 30 --no-pager\n')


if __name__ == '__main__':
    main()
PY

cat > "$scratch/mikrotik-lab.sh" <<'SH'
case $- in
    *i*)
        if [ -t 1 ] && [ -x /usr/local/bin/lab-status ]; then
            /usr/local/bin/lab-status || :
        fi
        ;;
esac
SH

install -D -m 0755 "$scratch/lab-status" /usr/local/bin/lab-status
install -D -m 0644 "$scratch/mikrotik-lab.sh" /etc/profile.d/mikrotik-lab.sh

if [[ $# == 0 ]]; then
  /usr/local/bin/lab-status
fi
