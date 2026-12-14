"""Embedded manager and MCP/Dashboard bridge for Rust mikrotik-mcp-gateway."""

import json
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from lab_store import LabStore


class GatewayBridge:
    def __init__(self, asset_dir, state_dir, store=None):
        self.asset_dir = Path(asset_dir).resolve()
        self.state_dir = Path(state_dir).resolve()
        self.store = store if store is not None else LabStore(self.state_dir)
        self.db_path = self.state_dir / 'gateway.db'
        self.port = self.store.get('web', {}).get('gateway_port')
        if self.port is None:
            self.port = self.store.seed('gateway_port', self._initial_port)
        self.token = self.store.seed('gateway_token', self._initial_token)
        self.binary = self._find_binary()
        self.process = None
        self.lock = threading.RLock()
        self.session_id = None
        self.tools_cache = None
        self.last_routers = dict.fromkeys(self.store.get('gateway_managed_ids', []))
        self.next_start = 0.0
        self.ready = False

    def _initial_port(self):
        if self.db_path.is_file():
            with closing(sqlite3.connect(self.db_path)) as db:
                table = db.execute("SELECT name FROM sqlite_master WHERE name='gateway_settings'").fetchone()
                if table:
                    row = db.execute("SELECT value_json FROM gateway_settings WHERE key='runtime_settings'").fetchone()
                    if row:
                        port = json.loads(row[0]).get('httpPort')
                        if type(port) is int and 1 <= port <= 65535:
                            return port
        return 8089

    def _initial_token(self):
        try:
            token = (self.state_dir / '.gateway.token').read_text(encoding='utf-8').strip()
        except FileNotFoundError:
            token = ''
        return token or secrets.token_hex(24)

    def _ensure_policy(self):
        now = datetime.now(timezone.utc).isoformat()
        with closing(sqlite3.connect(self.db_path, timeout=10)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            digest = hashlib.sha256(self.token.encode('utf-8')).hexdigest()
            policy = db.execute('SELECT id, role, enabled FROM access_policies WHERE token_hash=?',
                                (digest,)).fetchone()
            if policy and policy[0] != 'lab-bridge' and policy[1:] != ('admin', 1):
                self.token = secrets.token_hex(24)
                self.store.set('gateway_token', self.token)
                digest = hashlib.sha256(self.token.encode('utf-8')).hexdigest()
                policy = None
            if not policy or policy[0] == 'lab-bridge':
                db.execute("""
                    INSERT INTO access_policies
                        (id, label, token_hash, role, deny_power_actions, enabled, created_at, updated_at)
                    VALUES ('lab-bridge', 'MikroTik Lab', ?, 'admin', 0, 1, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET token_hash=excluded.token_hash, role='admin',
                        enabled=1, updated_at=excluded.updated_at
                """, (digest, now, now))
            db.execute("INSERT OR IGNORE INTO schema_meta VALUES ('setup_completed', ?)", (now,))

    def _find_binary(self):
        candidates = [
            self.asset_dir / 'bin' / 'mikrotik-mcp-gateway',
            self.asset_dir / 'bin' / 'mikrotik-mcp-gateway-linux-amd64',
            Path('/usr/local/bin/mikrotik-mcp-gateway'),
        ]
        for cand in candidates:
            if cand.is_file() and os.access(cand, os.X_ACCESS if hasattr(os, 'X_ACCESS') else os.X_OK):
                return cand
        found = shutil.which('mikrotik-mcp-gateway')
        return Path(found) if found else None

    def is_ready(self):
        proc = self.process
        if not self.ready:
            return False
        if proc is not None and proc.poll() is None:
            return True
        with self.lock:
            if self.process is proc:
                self.ready = False
                self.session_id = None
                self.tools_cache = None
        return False

    def ensure_running(self):
        if self.is_ready():
            return True
        if not self.binary or time.monotonic() < self.next_start:
            return False
        return self.start()

    def start(self):
        if not self.binary:
            return False
        with self.lock:
            if self.process and self.process.poll() is None:
                return self.ready
            self.next_start = time.monotonic() + 30
            self.ready = False
            self.session_id = None
            self.tools_cache = None
            self.last_routers = dict.fromkeys(self.last_routers)
            snap_dir = self.state_dir / 'gateway-snapshots'
            snap_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            log_path = self.state_dir / 'gateway.log'
            argv = [str(self.binary), '--http', '--host', '127.0.0.1', '--port', str(self.port),
                    '--db-path', str(self.db_path), '--snapshot-dir', str(snap_dir),
                    '--dashboard-allowed-ips', '127.0.0.1/32,::1/128']
            with log_path.open('ab') as log_file:
                try:
                    subprocess.run([*argv, '--container-import'], cwd=self.state_dir, env={},
                                   stdin=subprocess.DEVNULL, stdout=log_file, stderr=log_file,
                                   check=True, timeout=10)
                    self._ensure_policy()
                    self.process = subprocess.Popen(argv, cwd=self.state_dir, env={},
                                                    stdin=subprocess.DEVNULL, stdout=log_file,
                                                    stderr=log_file, start_new_session=True)
                except (OSError, sqlite3.Error, subprocess.SubprocessError) as exc:
                    log_file.write(f'Gateway: {exc}\n'.encode())
                    return False
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if self.process.poll() is not None:
                    break
                try:
                    health, _ = self._http_json('/healthz', timeout=0.5)
                    if isinstance(health, dict) and self.process.poll() is None:
                        self.ready = True
                        self.next_start = 0.0
                        return True
                except (OSError, ValueError):
                    pass
                time.sleep(0.2)
            self.stop()
            return False

    def stop(self):
        with self.lock:
            self.ready = False
            self.session_id = None
            self.tools_cache = None
            proc = self.process
            self.process = None
            if proc and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2)

    def _http_json(self, path, method='GET', body=None, headers=None, timeout=25):
        url = f'http://127.0.0.1:{self.port}{path}'
        req_headers = {'Authorization': f'Bearer {self.token}', 'Accept': 'application/json, text/event-stream'}
        if headers:
            req_headers.update(headers)
        data = None
        if body is not None:
            data = json.dumps(body).encode('utf-8')
            req_headers['Content-Type'] = 'application/json'
        req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode('utf-8', 'replace')
            sid = resp.headers.get('mcp-session-id') or resp.headers.get('Mcp-Session-Id')
            ctype = resp.headers.get('Content-Type', '')
            if 'text/event-stream' in ctype:
                for line in raw.splitlines():
                    if line.startswith('data:'):
                        chunk = line[5:].strip()
                        if chunk:
                            return json.loads(chunk), sid
                return {}, sid
            return (json.loads(raw) if raw.strip() else {}), sid

    def _ensure_session(self):
        if not self.is_ready():
            return None
        if self.session_id:
            return self.session_id
        payload = {
            'jsonrpc': '2.0',
            'id': 'lab-init',
            'method': 'initialize',
            'params': {
                'protocolVersion': '2025-03-26',
                'capabilities': {},
                'clientInfo': {'name': 'mikrotik-lab-bridge', 'version': '1.0.0'},
            },
        }
        _, sid = self._http_json('/mcp', 'POST', payload, timeout=8)
        self.session_id = sid
        if sid:
            try:
                self._http_json('/mcp', 'POST', {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
                                headers={'Mcp-Session-Id': sid}, timeout=5)
            except Exception:
                pass
        return sid

    def rpc(self, method, params=None, timeout=30):
        if not self.is_ready():
            return None
        with self.lock:
            sid = self._ensure_session()
            headers = {'Mcp-Session-Id': sid} if sid else {}
            payload = {'jsonrpc': '2.0', 'id': 'lab-rpc', 'method': method}
            if params is not None:
                payload['params'] = params
            try:
                res, _ = self._http_json('/mcp', 'POST', payload, headers=headers, timeout=timeout)
                return res
            except urllib.error.HTTPError as exc:
                if exc.code in (400, 404):
                    self.session_id = None
                    sid = self._ensure_session()
                    headers = {'Mcp-Session-Id': sid} if sid else {}
                    res, _ = self._http_json('/mcp', 'POST', payload, headers=headers, timeout=timeout)
                    return res
                raise

    def list_tools(self):
        if not self.is_ready():
            return []
        if self.tools_cache is not None:
            return self.tools_cache
        try:
            res = self.rpc('tools/list', {}, timeout=10)
            tools = (res or {}).get('result', {}).get('tools', [])
            if tools:
                self.tools_cache = tools
            return tools
        except Exception:
            return []

    def call_tool(self, name, args):
        res = self.rpc('tools/call', {'name': name, 'arguments': args or {}}, timeout=45)
        if not res:
            raise RuntimeError('Gateway MCP unavailable')
        if 'error' in res:
            raise RuntimeError(res['error'].get('message', 'Gateway MCP error'))
        return res['result']

    def sync_routers(self, active_routers):
        """Sync running CHR routers (id -> {http_port, api_port, password, model, comment}) into gateway."""
        if not self.is_ready():
            return
        with self.lock:
            before = set(self.last_routers)
            to_remove = set(self.last_routers) - set(active_routers)
            for rid in to_remove:
                try:
                    encoded = urllib.parse.quote(rid, safe='')
                    self._http_json(f'/api/dashboard/routers/{encoded}', 'DELETE', timeout=5)
                except urllib.error.HTTPError as exc:
                    if exc.code != 404:
                        continue
                except (OSError, ValueError):
                    continue
                self.last_routers.pop(rid, None)

            for rid, info in active_routers.items():
                if self.last_routers.get(rid) == info:
                    continue
                payload = {
                    'id': rid,
                    'host': '127.0.0.1',
                    'description': info.get('comment') or f"MikroTik Lab {info.get('model', 'CHR')}",
                    'tags': [t for t in ('lab', info.get('model')) if t],
                    'transportPreference': 'auto',
                    'username': 'admin',
                    'password': info['password'],
                    'restEnabled': True,
                    'restProtocol': 'http',
                    'restPort': info['http_port'],
                    'restTlsVerify': False,
                    'apiEnabled': True,
                    'apiTls': False,
                    'apiPort': info['api_port'],
                    'apiTlsVerify': False,
                }
                try:
                    self._http_json('/api/dashboard/routers', 'POST', payload, timeout=8)
                    self.last_routers[rid] = info
                except (OSError, ValueError):
                    continue
            if before != set(self.last_routers):
                self.store.set('gateway_managed_ids', sorted(self.last_routers))

    def proxy_dashboard(self, sub_path, method, headers, body=None):
        """Proxy /gateway/... requests cleanly to mikrotik-mcp-gateway on loopback."""
        if not self.is_ready():
            return 503, 'text/plain; charset=utf-8', b'mikrotik-mcp-gateway not running'
        target_path = sub_path or '/dashboard'
        url = f'http://127.0.0.1:{self.port}{target_path}'
        req_headers = {'Authorization': f'Bearer {self.token}'}
        if ctype := headers.get('Content-Type'):
            req_headers['Content-Type'] = ctype
        req = urllib.request.Request(url, data=body, headers=req_headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read()
                ct = resp.headers.get('Content-Type', 'application/octet-stream')
                if target_path == '/dashboard' and 'text/html' in ct:
                    # Rewrite dashboard fetch paths so API calls work under /gateway/ prefix
                    text = raw.decode('utf-8', 'replace')
                    text = text.replace("'/api/dashboard/", "'/gateway/api/dashboard/")
                    text = text.replace('"/api/dashboard/', '"/gateway/api/dashboard/')
                    text = text.replace('`/api/dashboard/', '`/gateway/api/dashboard/')
                    # Inject auth header and session token so Gateway Dashboard unlocks smoothly via Lab Web UI
                    inject = f"""<script>(function(){{try{{sessionStorage.setItem('mcp_dash_token','{self.token}');}}catch(e){{}}const origFetch=window.fetch;window.fetch=function(u,o){{o=o||{{}};const h=new Headers(o.headers||{{}});if(!h.has('Authorization'))h.set('Authorization','Bearer {self.token}');o.headers=h;return origFetch.call(this,u,o);}};}})();</script>"""
                    text = text.replace('<head>', '<head>' + inject, 1)
                    raw = text.encode('utf-8')
                return resp.status, ct, raw
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers.get('Content-Type', 'application/json'), exc.read()
