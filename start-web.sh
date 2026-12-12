#!/bin/sh
set -eu

cd "$(dirname "$0")"
bind=${LAB_WEB_BIND:-}
if [ -z "$bind" ]; then
    bind=$(ip -4 route get 192.0.2.1 2>/dev/null | awk '{for (i=1; i<NF; i++) if ($i=="src") {print $(i+1); exit}}')
fi
if [ -z "$bind" ]; then
    bind=$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for (i=1; i<NF; i++) if ($i=="src") {print $(i+1); exit}}')
fi
if [ -z "$bind" ]; then
    bind=$(hostname -I 2>/dev/null | awk '{for (i=1; i<=NF; i++) if ($i ~ /^[0-9]+\./ && $i !~ /^127\./) {print $i; exit}}')
fi
if [ -z "$bind" ]; then
    bind="0.0.0.0"
fi

exec python3 -u lab.py --bind "$bind" "$@"
