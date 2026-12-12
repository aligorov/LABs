#!/usr/bin/env bash
set -euo pipefail

REPO="${LABS_REPO:-aligorov/LABs}"
BRANCH="${LABS_BRANCH:-main}"
INSTALL_DIR="${LABS_INSTALL_DIR:-/opt/mikrotik-lab-web}"
SERVICE_USER="${LABS_USER:-lab}"
TOPOLOGY_PRESET="empty"
BIND_ADDR=""
PORT="${LABS_PORT:-8088}"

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

if [[ "$TOPOLOGY_PRESET" != "empty" && "$TOPOLOGY_PRESET" != "enterprise" ]]; then
  echo "Invalid --topology '$TOPOLOGY_PRESET' (expected 'empty' or 'enterprise')." >&2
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

TMP_DIR=""
cleanup() {
  if [[ -n "$TMP_DIR" && -d "$TMP_DIR" ]]; then
    rm -rf "$TMP_DIR"
  fi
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
  TMP_DIR="$(mktemp -d)"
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
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y --no-install-recommends \
  qemu-system-x86 \
  qemu-utils \
  python3 \
  openssh-client \
  curl \
  unzip \
  iproute2 \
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

if systemctl is-active --quiet mikrotik-lab-web.service 2>/dev/null; then
  log "Stopping existing mikrotik-lab-web.service for clean upgrade..."
  systemctl stop mikrotik-lab-web.service
fi

log "Deploying MikroTik Lab to $INSTALL_DIR..."
mkdir -p "$INSTALL_DIR"
cp -a "$SRC_DIR/." "$INSTALL_DIR/"
rm -rf "$INSTALL_DIR/.git" "$INSTALL_DIR/__pycache__"
find "$INSTALL_DIR" -name '._*' -delete
chown -R root:root "$INSTALL_DIR"
chmod 755 "$INSTALL_DIR" "$INSTALL_DIR/start-web.sh" "$INSTALL_DIR/ssh-askpass.sh"

mkdir -p "$INSTALL_DIR/bin"
GW_BIN="$INSTALL_DIR/bin/mikrotik-mcp-gateway"
if [[ -f "$SRC_DIR/bin/mikrotik-mcp-gateway-linux-amd64" ]]; then
  cp "$SRC_DIR/bin/mikrotik-mcp-gateway-linux-amd64" "$GW_BIN"
  chmod 755 "$GW_BIN"
elif [[ "$(uname -m)" == "x86_64" ]]; then
  GW_URL="https://github.com/${REPO}/releases/latest/download/mikrotik-mcp-gateway-linux-amd64"
  log "Downloading mikrotik-mcp-gateway from $GW_URL (56 MikroTik tools + Dashboard)..."
  if curl -fsSL "$GW_URL" -o "${GW_BIN}.tmp"; then
    mv "${GW_BIN}.tmp" "$GW_BIN"
    chmod 755 "$GW_BIN"
  else
    rm -f "${GW_BIN}.tmp"
    log "Note: mikrotik-mcp-gateway binary download skipped (fallback built-in MCP remains active)."
  fi
fi

install -d -m 700 -o "$SERVICE_USER" -g "$SERVICE_USER" "$DATA_DIR"
if [[ "$TOPOLOGY_PRESET" == "enterprise" && ! -f "$DATA_DIR/topology.json" && -f "$INSTALL_DIR/examples/enterprise-21-topology.json" ]]; then
  log "Seeding 21-node Enterprise topology into $DATA_DIR/topology.json..."
  install -m 600 -o "$SERVICE_USER" -g "$SERVICE_USER" \
    "$INSTALL_DIR/examples/enterprise-21-topology.json" "$DATA_DIR/topology.json"
fi

cat > /etc/default/mikrotik-lab-web <<EOF
# Optional overrides for MikroTik Lab Web
LAB_WEB_BIND=${BIND_ADDR}
LAB_WEB_PORT=${PORT}
EOF
chmod 644 /etc/default/mikrotik-lab-web

cat > /etc/systemd/system/mikrotik-lab-web.service <<EOF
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
Environment=HOME=${SERVICE_HOME}
Environment=PYTHONDONTWRITEBYTECODE=1
EnvironmentFile=-/etc/default/mikrotik-lab-web
ExecStart=/bin/sh -c 'exec ${INSTALL_DIR}/start-web.sh --port "\${LAB_WEB_PORT:-8088}"'
Restart=on-failure
RestartSec=3s
KillMode=mixed
TimeoutStopSec=150s

[Install]
WantedBy=multi-user.target
EOF

mkdir -p /etc/systemd/system/mikrotik-lab-web.service.d
cat > /etc/systemd/system/mikrotik-lab-web.service.d/limits.conf <<'EOF'
[Service]
LimitNOFILE=65536
EOF

log "Enabling and starting mikrotik-lab-web.service..."
systemctl daemon-reload
systemctl enable mikrotik-lab-web.service
systemctl restart mikrotik-lab-web.service

DETECTED_IP="$BIND_ADDR"
if [[ -z "$DETECTED_IP" || "$DETECTED_IP" == "0.0.0.0" ]]; then
  DETECTED_IP="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for (i=1; i<NF; i++) if ($i=="src") {print $(i+1); exit}}')"
  [[ -z "$DETECTED_IP" ]] && DETECTED_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
  [[ -z "$DETECTED_IP" ]] && DETECTED_IP="127.0.0.1"
fi

for _ in $(seq 1 15); do
  if curl -fsS "http://${DETECTED_IP}:${PORT}/api/models" >/dev/null 2>&1 || curl -fsS "http://127.0.0.1:${PORT}/api/models" >/dev/null 2>&1; then
    break
  fi
  sleep 1
done

cat <<EOF

============================================================
  MikroTik Lab установлен и запущен!
============================================================
  Web UI:      http://${DETECTED_IP}:${PORT}/
  MCP API:     http://${DETECTED_IP}:${PORT}/mcp
  Каталог:     ${INSTALL_DIR}
  Данные ВМ:   ${DATA_DIR}
  Сервис:      systemctl status mikrotik-lab-web.service
  Логи:        journalctl -u mikrotik-lab-web.service -f
============================================================
EOF
