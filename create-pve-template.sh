#!/usr/bin/env bash
set -euo pipefail

vmid=""
template_storage=local
rootfs_storage=local-lvm
net0="name=eth0,bridge=vmbr0,ip=dhcp"
cores=4
memory=8192
disk=64
port=8088
revision=main
accel=kvm
created=false
phase="Проверка параметров"

usage() {
  cat <<'EOF'
Создание LXC-шаблона MikroTik Lab. Запускайте от root на узле Proxmox VE.

  curl -fsSL https://raw.githubusercontent.com/aligorov/LABs/main/create-pve-template.sh |
    bash -s -- --vmid 9000

  --vmid ID                    Свободный ID шаблона, обязательный параметр
  --template-storage STORAGE   Хранилище базового образа, по умолчанию local
  --rootfs-storage STORAGE     Хранилище диска CT, по умолчанию local-lvm
  --net0 SPEC                  Сеть CT, по умолчанию name=eth0,bridge=vmbr0,ip=dhcp
  --cores N                    Число vCPU, по умолчанию 4
  --memory MIB                 Память, по умолчанию 8192 МиБ
  --disk GIB                   Размер диска, по умолчанию 64 ГиБ
  --port PORT                  Порт панели, по умолчанию 8088
  --ref REF                    Ветка, тег или коммит GitHub, по умолчанию main
  --tcg                        Программная эмуляция без /dev/kvm
  --help                       Показать эту справку
EOF
}

fail() {
  printf '%s\n' "$*" >&2
  exit 1
}

while (( $# )); do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --tcg) accel=tcg; shift; continue ;;
    --vmid|--template-storage|--rootfs-storage|--net0|--cores|--memory|--disk|--port|--ref)
      [[ -n "${2:-}" && "$2" != --* ]] || fail "Нужно значение для $1"
      case "$1" in
        --vmid) vmid=$2 ;;
        --template-storage) template_storage=$2 ;;
        --rootfs-storage) rootfs_storage=$2 ;;
        --net0) net0=$2 ;;
        --cores) cores=$2 ;;
        --memory) memory=$2 ;;
        --disk) disk=$2 ;;
        --port) port=$2 ;;
        --ref) revision=$2 ;;
      esac
      shift 2 ;;
    *) fail "Неизвестный параметр: $1" ;;
  esac
done

[[ "$vmid" =~ ^[1-9][0-9]{2,8}$ ]] || fail 'Укажите свободный --vmid от 100 до 999999999.'
for value in "$cores" "$memory" "$disk" "$port"; do
  [[ "$value" =~ ^[1-9][0-9]{0,5}$ ]] || fail 'Числовые параметры должны быть положительными целыми.'
done
(( port <= 65535 && cores <= 8192 )) || fail 'Порт или число vCPU вне допустимого диапазона.'
[[ "$revision" =~ ^[[:alnum:]][[:alnum:]/._-]*$ ]] || fail 'Некорректный --ref.'
(( EUID == 0 )) || fail 'Запустите скрипт от root на узле Proxmox VE.'
[[ "$(uname -m)" == x86_64 ]] || fail 'Нужен узел Proxmox VE x86_64.'
for command in pct pveam pvesh; do
  command -v "$command" >/dev/null || fail "Команда $command доступна на хосте Proxmox VE."
done
[[ -c /dev/net/tun ]] || fail 'На хосте отсутствует /dev/net/tun для тестовых ПК.'
if [[ "$accel" == kvm ]]; then
  [[ -c /dev/kvm ]] || fail 'На хосте отсутствует /dev/kvm. Для TCG укажите --tcg.'
fi
pvesh get /cluster/nextid --vmid "$vmid" >/dev/null

trap 'status=$?; if (( status != 0 )); then
  printf "Ошибка на этапе «%s».\n" "$phase" >&2
  if [[ "$created" == true ]]; then
    printf "Контейнер %s сохранён для диагностики. Конфигурация: pct config %s\n" "$vmid" "$vmid" >&2
  fi
fi' EXIT

phase="Загрузка Debian 12"
pveam update
base_image=$(pveam available --section system |
  awk '$2 ~ /^debian-12-standard_.*_amd64\.tar\.(zst|xz|gz)$/ {print $2}' | sort -V | tail -n 1)
[[ -n "$base_image" ]] || fail 'В каталоге pveam отсутствует Debian 12 amd64.'
base_volume="$template_storage:vztmpl/$base_image"
available_images=$(pveam list "$template_storage")
if ! awk -v volume="$base_volume" '$1 == volume {found=1} END {exit !found}' <<< "$available_images"; then
  pveam download "$template_storage" "$base_image"
fi

phase="Создание LXC"
pct create "$vmid" "$base_volume" --hostname mikrotik-lab-template \
  --arch amd64 --ostype debian --unprivileged 1 --features nesting=1 \
  --cores "$cores" --memory "$memory" --swap 512 --rootfs "$rootfs_storage:$disk" \
  --net0 "$net0" --onboot 0
created=true
pct start "$vmid"

phase="Установка версии из GitHub"
pct exec "$vmid" -- bash -es -- "$revision" "$port" <<'GUEST_INSTALL'
set -euo pipefail
apt-get -o Acquire::Retries=3 update --error-on=any
apt-get -o Acquire::Retries=3 install -y --no-install-recommends git ca-certificates
checkout=$(mktemp -d)
trap 'rm -rf -- "$checkout"' EXIT
git -C "$checkout" init --quiet
git -C "$checkout" fetch --depth 1 https://github.com/aligorov/LABs.git "$1"
git -C "$checkout" checkout --quiet --detach FETCH_HEAD
printf 'MikroTik Lab commit: %s\n' "$(git -C "$checkout" rev-parse HEAD)"
bash "$checkout/install.sh" --bind 127.0.0.1 --port "$2" --topology empty
python3 -B - "$(git -C "$checkout" rev-parse HEAD)" <<'PY'
import hashlib, json, sys
from pathlib import Path
app = Path('/opt/mikrotik-lab-web')
build = json.loads((app / 'build.json').read_bytes())
if build.get('revision') != sys.argv[1]:
    raise SystemExit('Установленная ревизия не соответствует выбранному коммиту')
if build.get('gatewaySha256') != hashlib.sha256((app / 'bin/mikrotik-mcp-gateway').read_bytes()).hexdigest():
    raise SystemExit('Не совпала контрольная сумма Gateway')
PY
if [[ -f "$checkout/install-lab-console.sh" ]]; then
  bash "$checkout/install-lab-console.sh" --install-only
fi
GUEST_INSTALL

phase="Подключение устройств"
lab_uid=$(pct exec "$vmid" -- id -u lab)
if [[ "$accel" == kvm ]]; then
  pct exec "$vmid" -- groupadd --force kvm
  pct exec "$vmid" -- usermod -aG kvm lab
  kvm_entry=$(pct exec "$vmid" -- getent group kvm)
  IFS=: read -r _ _ kvm_gid _ <<< "$kvm_entry"
fi
pct shutdown "$vmid" --timeout 180
pct set "$vmid" --dev0 "path=/dev/net/tun,uid=$lab_uid,mode=0600"
if [[ "$accel" == kvm ]]; then
  pct set "$vmid" --dev1 "path=/dev/kvm,gid=$kvm_gid,mode=0660"
fi
pct start "$vmid"

phase="Проверка панели, Gateway, QEMU и тестового ПК"
pct exec "$vmid" -- bash -es -- "$port" "$accel" <<'GUEST_CHECK'
set -euo pipefail
printf '%s\n' '{"execute":"qmp_capabilities"}' '{"execute":"quit"}' |
  timeout 30 runuser -u lab -- qemu-system-x86_64 -machine "pc,accel=$2" \
    -nodefaults -display none -monitor none -serial none -m 128 -S -qmp stdio

python3 - "$1" <<'PY'
import json
from http.cookiejar import CookieJar
import secrets
import sys
import time
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener

base = 'http://127.0.0.1:' + sys.argv[1]
client = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))
csrf = None


def api(path, body=None, method=None):
    data = None if body is None else json.dumps(body).encode()
    headers = {'Content-Type': 'application/json'}
    if csrf and (data is not None or method not in (None, 'GET')):
        headers['X-CSRF-Token'] = csrf
    request = Request(base + path, data=data, headers=headers, method=method)
    with client.open(request, timeout=5) as response:
        return json.load(response)


for _ in range(60):
    try:
        try:
            health = api('/api/health')
        except HTTPError as exc:
            if exc.code != 404:
                raise
            health = {'ok': bool(api('/api/models').get('models'))}
        if health.get('ok'):
            break
    except OSError:
        pass
    time.sleep(1)
else:
    raise SystemExit('Панель не отвечает. Проверьте журнал mikrotik-lab-web.service.')

if 'setupRequired' in health:
    if not health['setupRequired']:
        raise SystemExit('Проверка шаблона требует чистого состояния без пользователей.')
    setup = api('/api/auth/setup', {'username': 'template-check', 'password': secrets.token_urlsafe(32)})
    csrf = setup['csrfToken']

with open('/opt/mikrotik-lab-web/build.json') as version:
    build = json.load(version)
if health.get('revision') != build['revision']:
    raise SystemExit('Веб-панель запущена из другой версии приложения')
if 'racks' not in api('/api/design/racks') or 'nodes' not in api('/api/lab?scope=real'):
    raise SystemExit('Не прошла проверка стоек и мониторинга')
models = api('/api/models')
for _ in range(60):
    try:
        gateway = api('/api/mcp')
        if models.get('models') and gateway.get('gatewayReady') and gateway.get('gatewayToolsCount'):
            break
    except OSError:
        pass
    time.sleep(1)
else:
    raise SystemExit('Панель или встроенный Gateway не готовы. Проверьте журнал mikrotik-lab-web.service.')

snapshot = api('/api/nodes', {'name': 'TemplateCheck', 'kind': 'pc', 'ports': 1, 'x': 0, 'y': 0})
slot = next(node['id'] for node in snapshot['nodes'] if node['name'] == 'TemplateCheck')
path = f'/api/nodes/{slot}'
api(path + '/settings', {'network': {
    'mode': 'static', 'address': '192.0.2.10/24', 'gateway': '192.0.2.1', 'dns': '192.0.2.1',
}}, 'PATCH')
api(path + '/start', {})
for _ in range(30):
    node = next(n for n in api('/api/lab')['nodes'] if n['id'] == slot)
    if node['status'] == 'running':
        break
    if node['status'] == 'error':
        raise SystemExit(f'Тестовый ПК не запустился: {node.get("error")}. Проверьте доступ к TAP и namespaces.')
    time.sleep(1)
else:
    raise SystemExit('Тестовый ПК не перешёл в running.')
print(f'Панель, тестовый ПК и Gateway ({gateway["gatewayToolsCount"]} инструментов) готовы.')
PY
GUEST_CHECK

phase="Подготовка чистого состояния"
pct exec "$vmid" -- bash -es -- "$port" <<'GUEST_SEAL'
set -euo pipefail
systemctl stop mikrotik-lab-web
# This directory belongs to the new container and contains only installation and smoke-test state.
state=/home/lab/.local/share/mikrotik-lab-web
runuser -u lab -- rm -rf -- "$state"
runuser -u lab -- python3 -B /opt/mikrotik-lab-web/lab.py --state "$state" \
  --configure --bind 0.0.0.0 --port "$1" --topology empty >/dev/null
GUEST_SEAL
pct shutdown "$vmid" --timeout 180

phase="Преобразование в шаблон"
pct template "$vmid"
printf 'Шаблон MikroTik Lab CT %s создан.\n' "$vmid"
printf 'Клонирование: pct clone %s <СВОБОДНЫЙ_VMID> --full 1 --storage %s --hostname mikrotik-lab\n' \
  "$vmid" "$rootfs_storage"
