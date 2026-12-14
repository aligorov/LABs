#!/usr/bin/env bash
set -euo pipefail

REPO="aligorov/LABs"
BRANCH="main"
INSTALL_DIR="/opt/mikrotik-lab-web"
SERVICE_USER="lab"
TOPOLOGY_PRESET=""
BIND_ADDR=""
PORT=""

usage() {
  cat <<'EOF'
MikroTik Lab installer (Debian / Ubuntu)

Usage:
  sudo ./install.sh [options]
  curl -fsSL https://raw.githubusercontent.com/aligorov/LABs/main/install.sh | sudo bash -s -- [options]

Options:
  --topology <empty|enterprise>  Initial topology if none exists yet (default: empty)
  --bind <IPv4>                  Explicit bind IPv4 for Web UI & forwarded ports
  --port <PORT>                  Web UI port (default: 8088)
  --repo <owner/name>            GitHub repository when piped via curl (default: aligorov/LABs)
  --branch <branch>              GitHub branch (default: main)
  --install-dir <path>           Installation directory (default: /opt/mikrotik-lab-web)
  --user <name>                  Service user (default: lab)
  -h, --help                     Show this help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --topology)
      TOPOLOGY_PRESET="${2:-}"
      shift 2
      ;;
    --bind)
      BIND_ADDR="${2:-}"
      shift 2
      ;;
    --port)
      PORT="${2:-}"
      shift 2
      ;;
    --repo)
      REPO="${2:-}"
      shift 2
      ;;
    --branch)
      BRANCH="${2:-}"
      shift 2
      ;;
    --install-dir)
      INSTALL_DIR="${2:-}"
      shift 2
      ;;
    --user)
      SERVICE_USER="${2:-}"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
done

if [[ -n "$TOPOLOGY_PRESET" && "$TOPOLOGY_PRESET" != "empty" && "$TOPOLOGY_PRESET" != "enterprise" ]]; then
  echo "Invalid --topology '$TOPOLOGY_PRESET' (expected 'empty' or 'enterprise')." >&2
  exit 1
fi
if [[ ! "$INSTALL_DIR" =~ ^(/[a-zA-Z0-9_.-]+)+$ || "$INSTALL_DIR" =~ (^|/)\.\.?(/|$) || ! "$SERVICE_USER" =~ ^[a-z_][a-z0-9_-]*$ ]]; then
  echo "Invalid installation directory or service user." >&2
  exit 1
fi

if [[ "$(id -u)" -ne 0 ]]; then
  echo "Please run as root (e.g. sudo bash install.sh)." >&2
  exit 1
fi

if ! command -v apt-get >/dev/null 2>&1; then
  echo "Only Debian/Ubuntu systems with apt-get are supported automatically." >&2
  exit 1
fi

log() {
  printf '\033[1;36m[LABs]\033[0m %s\n' "$*"
}

TMP_DIR="$(mktemp -d)"
STAGING=""
DEPLOYING=false
HAD_SERVICE=false
SETTINGS_WRITTEN=false
UNIT="mikrotik-lab-web.service"
UNIT_PATH="/etc/systemd/system/$UNIT"
cleanup() {
  local status=$?
  local rollback_failed=false
  if (( status != 0 )) && [[ "$DEPLOYING" == true ]]; then
    set +e
    log "Restoring the previous installation after a failed upgrade..."
    systemctl stop "$UNIT" || true
    if [[ "$SETTINGS_WRITTEN" == true ]]; then
      runuser -u "$SERVICE_USER" -- python3 -B "$INSTALL_DIR/lab.py" --state "$DATA_DIR" --configure \
        --bind "$OLD_BIND" --port "$OLD_PORT" --topology "$OLD_PRESET" >/dev/null || rollback_failed=true
    fi
    if [[ -e "$STAGING/previous" ]]; then
      if ! rm -rf -- "$INSTALL_DIR" || ! mv -- "$STAGING/previous" "$INSTALL_DIR"; then
        rollback_failed=true
      fi
    elif [[ ! -e "$STAGING/release" ]]; then
      rm -rf -- "$INSTALL_DIR"
    fi
    if [[ -f "$TMP_DIR/previous.service" ]]; then
      install -m 644 "$TMP_DIR/previous.service" "$UNIT_PATH" || rollback_failed=true
    else
      rm -f -- "$UNIT_PATH"
    fi
    systemctl daemon-reload || rollback_failed=true
    if [[ "$HAD_SERVICE" == true ]]; then
      systemctl start "$UNIT" || rollback_failed=true
    fi
  fi
  if [[ "$rollback_failed" == true ]]; then
    echo "Automatic rollback was incomplete. Recovery files remain in $STAGING and $TMP_DIR." >&2
  else
    [[ -z "$STAGING" ]] || rm -rf -- "$STAGING"
    rm -rf -- "$TMP_DIR"
  fi
  exit "$status"
}
trap cleanup EXIT

SCRIPT_DIR=""
if [[ -n "${BASH_SOURCE[0]:-}" && -f "${BASH_SOURCE[0]}" ]]; then
  SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi

if [[ -n "$SCRIPT_DIR" && -f "$SCRIPT_DIR/lab.py" && -d "$SCRIPT_DIR/ui" ]]; then
  SRC_DIR="$SCRIPT_DIR"
  log "Using local repository files from $SRC_DIR"
else
  TARBALL="$TMP_DIR/labs.tar.gz"
  URL="https://github.com/${REPO}/archive/refs/heads/${BRANCH}.tar.gz"
  log "Downloading $REPO ($BRANCH) from $URL..."
  if ! command -v curl >/dev/null 2>&1; then
    apt-get update -y
    apt-get install -y --no-install-recommends curl ca-certificates tar
  fi
  curl -fsSL "$URL" -o "$TARBALL"
  tar -xzf "$TARBALL" -C "$TMP_DIR"
  SRC_DIR="$(find "$TMP_DIR" -mindepth 1 -maxdepth 1 -type d | head -n 1)"
  if [[ -z "$SRC_DIR" || ! -f "$SRC_DIR/lab.py" ]]; then
    echo "Downloaded archive does not contain lab.py" >&2
    exit 1
  fi
fi

log "Installing OS dependencies (QEMU, Python 3, SSH, tools)..."
apt-get update -y
apt-get install -y --no-install-recommends \
  qemu-system-x86 \
  qemu-utils \
  python3 \
  openssh-client \
  sshpass \
  curl \
  unzip \
  iproute2 \
  iputils-ping \
  traceroute \
  ca-certificates

if ! id -u "$SERVICE_USER" >/dev/null 2>&1; then
  log "Creating user '$SERVICE_USER'..."
  useradd -m -s /bin/bash "$SERVICE_USER"
fi

if getent group kvm >/dev/null 2>&1 && [[ -e /dev/kvm ]]; then
  usermod -aG kvm "$SERVICE_USER" || true
  log "Added '$SERVICE_USER' to 'kvm' group (/dev/kvm detected)."
else
  log "Warning: /dev/kvm not found; QEMU will fall back to TCG software emulation (nested virtualization recommended)."
fi

SERVICE_HOME="$(getent passwd "$SERVICE_USER" | cut -d: -f6)"
DATA_DIR="$SERVICE_HOME/.local/share/mikrotik-lab-web"

if [[ -e "$INSTALL_DIR" && ! -f "$INSTALL_DIR/lab.py" ]]; then
  echo "The installation directory already exists and does not contain MikroTik Lab." >&2
  exit 1
fi

log "Preparing the installation before stopping the service..."
mkdir -p "$(dirname "$INSTALL_DIR")"
STAGING="$(mktemp -d "$(dirname "$INSTALL_DIR")/.mikrotik-lab.XXXXXX")"
RELEASE="$STAGING/release"
mkdir "$RELEASE"
cp -a "$SRC_DIR/"*.py "$SRC_DIR/start-web.sh" "$SRC_DIR/topology.json" "$SRC_DIR/"{ui,examples} "$RELEASE/"
if [[ -d "$SRC_DIR/configs" ]]; then
  cp -a "$SRC_DIR/configs" "$RELEASE/"
fi
find "$RELEASE" -name '._*' -delete
python3 -B -c 'import sys; from pathlib import Path; [compile(p.read_bytes(), str(p), "exec") for p in Path(sys.argv[1]).glob("*.py")]' "$RELEASE"

mkdir -p "$RELEASE/bin"
GW_BIN="$RELEASE/bin/mikrotik-mcp-gateway"
if [[ -f "$SRC_DIR/bin/mikrotik-mcp-gateway-linux-amd64" ]]; then
  install -m 755 "$SRC_DIR/bin/mikrotik-mcp-gateway-linux-amd64" "$GW_BIN"
elif [[ "$(uname -m)" == "x86_64" ]]; then
  GW_ASSET="mikrotik-mcp-gateway-linux-amd64"
  GW_TAG="v1.1.0"
  GW_DIGEST="4e6678f63f114aba094b9069917cefe0edb5a5e11b30fc7e2209a6d73a3c28e3"
  if curl -fsSL --max-time 60 "https://github.com/$REPO/releases/download/$GW_TAG/$GW_ASSET" -o "$TMP_DIR/gateway" &&
    printf '%s  %s\n' "$GW_DIGEST" "$TMP_DIR/gateway" | sha256sum --check --status; then
    install -m 755 "$TMP_DIR/gateway" "$GW_BIN"
  elif [[ -x "$INSTALL_DIR/bin/mikrotik-mcp-gateway" ]]; then
    install -m 755 "$INSTALL_DIR/bin/mikrotik-mcp-gateway" "$GW_BIN"
    log "Using the previously installed Gateway."
  else
    log "Gateway release could not be verified. The integrated Python MCP remains available."
  fi
fi

REVISION=""
if [[ -d "$SRC_DIR/.git" || -f "$SRC_DIR/.git" ]] && command -v git >/dev/null; then
  if git -C "$SRC_DIR" diff --quiet HEAD --; then
    REVISION="$(git -C "$SRC_DIR" rev-parse HEAD)"
  fi
elif [[ -f "$TMP_DIR/labs.tar.gz" ]]; then
  REVISION="$(python3 -B -c 'import tarfile, sys
with tarfile.open(sys.argv[1]) as tar:
    print(tar.pax_headers.get("comment", ""))' "$TMP_DIR/labs.tar.gz")"
fi
python3 -B - "$RELEASE" "$REVISION" <<'PY'
import hashlib, json, re, sys
from pathlib import Path
root = Path(sys.argv[1])
gateway = root / 'bin/mikrotik-mcp-gateway'
files = [*root.glob('*.py'), *root.glob('ui/**/*'), *root.glob('examples/**/*'), root / 'topology.json']
tree = hashlib.sha256()
for file in sorted(files):
    if file.is_file() and '__pycache__' not in file.parts:
        tree.update(file.relative_to(root).as_posix().encode() + b'\0' + hashlib.sha256(file.read_bytes()).digest())
revision = sys.argv[2] if re.fullmatch('[a-f0-9]{40}', sys.argv[2]) else 'tree-' + tree.hexdigest()
(root / 'build.json').write_text(json.dumps({
    'revision': revision, 'gatewaySha256': hashlib.sha256(gateway.read_bytes()).hexdigest() if gateway.is_file() else None,
}))
PY

chown -R root:root "$RELEASE"
chmod 755 "$RELEASE" "$RELEASE/start-web.sh"
install -d -m 700 -o "$SERVICE_USER" -g "$SERVICE_USER" "$DATA_DIR"
log "Checking existing RouterOS templates and topology..."
python3 -B "$RELEASE/template_store.py" --state "$DATA_DIR" --previous "$INSTALL_DIR" --preset "$TOPOLOGY_PRESET"
if [[ -d "$RELEASE/configs" ]]; then
  chown -R root:"$(id -gn "$SERVICE_USER")" "$RELEASE/configs"
  chmod 750 "$RELEASE/configs"
  find "$RELEASE/configs" -type f -exec chmod 640 {} +
fi
DEFAULT_BIND="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for (i=1; i<NF; i++) if ($i=="src") {print $(i+1); exit}}' || true)"
if [[ -z "$DEFAULT_BIND" ]]; then
  DEFAULT_BIND="127.0.0.1"
fi
if [[ -e "$UNIT_PATH" ]]; then
  cp "$UNIT_PATH" "$TMP_DIR/previous.service"
fi
if systemctl is-active --quiet "$UNIT"; then
  HAD_SERVICE=true
fi
DEPLOYING=true
if [[ "$HAD_SERVICE" == true ]]; then
  log "Stopping existing $UNIT..."
  systemctl stop "$UNIT"
fi
if [[ -e "$INSTALL_DIR" ]]; then
  mv -- "$INSTALL_DIR" "$STAGING/previous"
fi
mv -- "$RELEASE" "$INSTALL_DIR"

CONFIGURE=(runuser -u "$SERVICE_USER" -- python3 -B "$INSTALL_DIR/lab.py" --state "$DATA_DIR"
           --configure --default-bind "$DEFAULT_BIND" --legacy-web-settings /etc/default/mikrotik-lab-web)
OLD_SETTINGS="$("${CONFIGURE[@]}")"
read -r OLD_BIND OLD_PORT OLD_PRESET <<< "$OLD_SETTINGS"
if [[ -n "$BIND_ADDR" ]]; then CONFIGURE+=(--bind "$BIND_ADDR"); fi
if [[ -n "$PORT" ]]; then CONFIGURE+=(--port "$PORT"); fi
if [[ -n "$TOPOLOGY_PRESET" ]]; then CONFIGURE+=(--topology "$TOPOLOGY_PRESET"); fi
NEW_SETTINGS="$("${CONFIGURE[@]}")"
SETTINGS_WRITTEN=true
read -r BIND_ADDR PORT _ <<< "$NEW_SETTINGS"

cat > "$TMP_DIR/new.service" <<EOF
[Unit]
Description=MikroTik CHR web lab
Wants=network-online.target
After=network-online.target
StartLimitIntervalSec=0

[Service]
Type=simple
User=${SERVICE_USER}
Group=${SERVICE_USER}
WorkingDirectory=${INSTALL_DIR}
ExecStart=${INSTALL_DIR}/start-web.sh --state "${DATA_DIR}"
Restart=on-failure
RestartSec=3s
KillMode=mixed
TimeoutStopSec=150s
LimitNOFILE=65536

[Install]
WantedBy=multi-user.target
EOF

install -m 644 "$TMP_DIR/new.service" "$UNIT_PATH"
log "Starting $UNIT..."
systemctl daemon-reload
systemctl start "$UNIT"

DETECTED_IP="$BIND_ADDR"
CHECK_IP="$BIND_ADDR"
if [[ "$BIND_ADDR" == "0.0.0.0" ]]; then
  DETECTED_IP="$DEFAULT_BIND"
  CHECK_IP="127.0.0.1"
fi

READY=false
for _ in $(seq 1 15); do
  if systemctl is-active --quiet "$UNIT" && curl -fsS --noproxy '*' --max-time 1 "http://$CHECK_IP:$PORT/api/health" >/dev/null 2>&1; then
    READY=true
    break
  fi
  sleep 1
done
if [[ "$READY" != true ]]; then
  echo "NetForge Studio did not pass the HTTP readiness check." >&2
  exit 1
fi
systemctl enable "$UNIT"

cat <<EOF

============================================================
  NetForge Studio установлен и запущен!
============================================================
  Web UI:      http://${DETECTED_IP}:${PORT}/
  MCP API:     http://${DETECTED_IP}:${PORT}/mcp
  Каталог:     ${INSTALL_DIR}
  Данные ВМ:   ${DATA_DIR}
  Сервис:      systemctl status mikrotik-lab-web.service
  Восстановление администратора при остановленном сервисе:
    systemctl stop $UNIT
    runuser -u ${SERVICE_USER} -- python3 ${INSTALL_DIR}/lab.py --state "${DATA_DIR}" --reset-admin admin
    systemctl start $UNIT
  Логи:        journalctl -u mikrotik-lab-web.service -f
============================================================
EOF
