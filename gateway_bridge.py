"""Embedded manager and MCP/Dashboard bridge for Rust mikrotik-mcp-gateway."""

import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request


class GatewayBridge:
    def __init__(self, asset_dir, state_dir):
        self.asset_dir = Path(asset_dir)
        self.state_dir = Path(state_dir)
        self.port = int(os.environ.get('LAB_GATEWAY_PORT', '8089'))
        token_file = self.state_dir / '.gateway.token'
        saved = token_file.read_text(encoding='utf-8').strip() if token_file.is_file() else ''
        if saved:
            self.token = saved
        else:
            # Remove orphaned DB without matching token file so gateway SQLite SSoT matches token
            (self.state_dir / 'gateway.db').unlink(missing_ok=True)
            self.token = secrets.token_hex(24)
            self.state_dir.mkdir(parents=True, exist_ok=True)
            token_file.write_text(self.token + '\n', encoding='utf-8')
            os.chmod(token_file, 0o600)
        self.binary = self._find_binary()
        self.process = None
        self.lock = threading.RLock()
        self.session_id = None
        self.tools_cache = None
        self.last_routers = {}
        self.ready = False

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

    def start(self):
        if not self.binary:
            return False
        with self.lock:
            if self.process and self.process.poll() is None:
                return True
            db_path = self.state_dir / 'gateway.db'
            snap_dir = self.state_dir / 'gateway-snapshots'
            snap_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            log_path = self.state_dir / 'gateway.log'
            env = {
                'PATH': os.environ.get('PATH', '/usr/local/bin:/usr/bin:/bin'),
                'HOME': str(self.state_dir),
                'MCP_HOST': '127.0.0.1',
                'MCP_PORT': str(self.port),
                'MCP_TRANSPORT': 'http',
                'MCP_BEARER_TOKEN': self.token,
                'MCP_ALLOWED_HOSTS': '*',
                'MCP_ALLOW_INSECURE_NO_AUTH': 'false',
                'MCP_DASHBOARD_ENABLED': 'true',
                'MCP_DASHBOARD_ALLOWED_IPS': '127.0.0.1/32,::1/128',
                'MCP_DB_PATH': str(db_path),
                'MCP_SNAPSHOT_DIR': str(snap_dir),
                'MCP_HEALTH_STATE_FILE': str(self.state_dir / '.gateway.health'),
            }
            log_file = log_path.open('ab')
            self.process = subprocess.Popen(
                [str(self.binary)],
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log_file,
                stderr=log_file,
                start_new_session=True,
            )
            log_file.close()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                with socket.create_connection(('127.0.0.1', self.port), timeout=0.5):
                    self.ready = True
                    return True
            except OSError:
                if self.process.poll() is not None:
                    break
                time.sleep(0.2)
        return False

    def stop(self):
        with self.lock:
            self.ready = False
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
        if not self.ready:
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
        if not self.ready:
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
        if not self.ready:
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
        if not self.ready:
            return
        with self.lock:
            to_remove = set(self.last_routers) - set(active_routers)
            for rid in to_remove:
                try:
                    self._http_json(f'/api/dashboard/routers/{rid}', 'DELETE', timeout=5)
                except Exception:
                    pass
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
                except Exception:
                    pass

    def proxy_dashboard(self, sub_path, method, headers, body=None):
        """Proxy /gateway/... requests cleanly to mikrotik-mcp-gateway on loopback."""
        if not self.ready:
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
