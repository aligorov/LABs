"""HTTP/REST request handler for NetForge Studio."""

import hashlib
import hmac
import http.cookies
from http.server import BaseHTTPRequestHandler
import json
import mimetypes
import queue
import re
import secrets
import shutil
import sqlite3
import subprocess
import tempfile
import time
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

from archive_store import ArchiveError, MAX_ARCHIVE
from auditor import apply_vlan_fix, run_failover_test, run_network_audit
from auth_notify import AuthError, ROLE_LABELS
from capsman import apply_wifi_action, get_wifi_state
from design_catalog import DESIGN_MODELS
from design_engine import build_design_bom, generate_node_cli, run_design_audit
from graph_schema import ASSET, MAX_JSON, MAX_SETTINGS_JSON, RequestError
from images import ImageError
from models_catalog import MIKROTIK_MODELS, VENDOR_MODELS

WORKSPACE_GRAPH_ROUTES = ('/api/lab', '/api/nodes', '/api/links', '/api/notes', '/api/groups', '/api/design/', '/api/design/racks')


class Handler(BaseHTTPRequestHandler):
    def send_headers(self, size, content_type, status=200, attachment=None, extra_headers=None):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(size))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('X-Frame-Options', 'DENY')
        if attachment:
            self.send_header('Content-Disposition', f'attachment; filename="{attachment}"')
        for k, v in (extra_headers or []):
            self.send_header(k, v)
        self.end_headers()

    def reply(self, body, content_type, status=200, extra_headers=None):
        self.send_headers(len(body), content_type, status, extra_headers=extra_headers)
        self.wfile.write(body)

    def json_reply(self, data, status=200, extra_headers=None):
        self.reply(json.dumps(data, ensure_ascii=False).encode(), 'application/json; charset=utf-8', status, extra_headers=extra_headers)

    @staticmethod
    def _generate_config(graph, slot):
        try:
            return generate_node_cli(graph, slot)
        except ValueError as exc:
            raise RequestError(str(exc), 404) from exc

    def _session_cookie_header(self, sid, clear=False):
        jar = http.cookies.SimpleCookie()
        jar['nf_session'] = '' if clear else sid
        jar['nf_session']['path'] = '/'
        jar['nf_session']['httponly'] = True
        jar['nf_session']['samesite'] = 'Lax'
        if clear:
            jar['nf_session']['max-age'] = 0
        else:
            jar['nf_session']['max-age'] = 12 * 3600
        if (self.headers.get('X-Forwarded-Proto') or '').lower() == 'https':
            jar['nf_session']['secure'] = True
        return ('Set-Cookie', jar.output(header='').strip())

    def _client_ip(self):
        fwd = (self.headers.get('X-Forwarded-For') or '').split(',')[0].strip()
        return fwd or (self.client_address[0] if self.client_address else '')

    @staticmethod
    def _required_role(path, method):
        if path.startswith('/api/users') or path.startswith('/api/notifications') or path == '/api/audit-log':
            return 'admin'
        if path == '/api/mcp' and method != 'GET':
            return 'admin'
        if path == '/api/mcp/token':
            return 'admin'
        if path == '/api/ai/config' and method != 'GET':
            return 'admin'
        if path.startswith('/api/images/') and method != 'GET':
            return 'admin'
        if path == '/gateway' or path.startswith('/gateway/'):
            return 'engineer'
        if method == 'GET' and re.fullmatch(r'/api/real/neighbors/\d+', path):
            return 'monitor'
        if method == 'GET':
            if (path in ('/api/credentials', '/api/lab/archive', '/api/lab/diff', '/api/export.zip')
                    or re.fullmatch(r'/api/nodes/\d+/(?:credentials|script|export)', path)
                    or path.endswith(('/pcap', '/packets'))):
                return 'operator'
            return 'viewer'
        # Mutating endpoints
        if path in ('/api/ai/chat', '/api/ai/confirm', '/api/auth/password', '/api/auth/token', '/api/workspace/clone-from-shared', '/api/real/clone-to-personal') or path.startswith('/api/shares'):
            return 'viewer'
        if path in ('/api/real/poll', '/api/real/cli', '/api/real/scan', '/api/real/snmp-inspect'):
            return 'monitor'
        if path in ('/api/lab/start', '/api/lab/stop', '/api/nodes/power', '/api/lab/audit', '/api/lab/failover-test', '/api/ai/test'):
            return 'operator'
        if re.fullmatch(r'/api/nodes/\d+/(start|stop|console|terminal|credentials)', path):
            return 'operator'
        if re.fullmatch(r'/api/groups/[A-Za-z0-9_-]+/(start|stop)', path):
            return 'operator'
        if re.fullmatch(r'/api/links/[A-Za-z0-9-]+/(state|pcap)', path):
            return 'operator'
        return 'engineer'

    def _check_auth(self, lab, path, method):
        user, csrf, auth_type = lab.auth.authenticate_request(self.headers)
        if not lab.auth.has_users():
            raise AuthError('Требуется первичная настройка администратора', 401)
        if not user:
            raise AuthError('Требуется авторизация', 401)
        if method != 'GET' and auth_type == 'cookie':
            sent_csrf = self.headers.get('X-CSRF-Token') or ''
            if not csrf or not hmac.compare_digest(sent_csrf, csrf):
                raise AuthError('Неверный CSRF-токен. Обновите страницу.', 403)
        needed = self._required_role(path, method)
        if not lab.auth.has_min_role(user, needed):
            raise AuthError(f'Недостаточно прав (требуется роль: {ROLE_LABELS.get(needed, needed)})', 403)
        return user

    def read_json(self, limit=MAX_JSON, allow_empty=False):
        if self.headers.get('Sec-Fetch-Site') == 'cross-site':
            raise RequestError('Запрос с другого сайта отклонён', 403)
        try:
            size = int(self.headers.get('Content-Length', '0'))
            if allow_empty and size == 0:
                return {}
            if self.headers.get_content_type() != 'application/json':
                raise RequestError('Ожидается application/json', 415)
            if size > limit:
                raise RequestError('Размер тела запроса превышает допустимый', 413)
            if size <= 0:
                raise ValueError()
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError()
            return data
        except ValueError as exc:
            raise RequestError('Некорректный JSON') from exc

    def archive_request(self, lab, path, method):
        if self.headers.get('Sec-Fetch-Site') == 'cross-site':
            raise RequestError('Запрос с другого сайта отклонён', 403)
        if path == '/api/lab/archive':
            if method == 'GET':
                with tempfile.TemporaryFile(dir=lab.state) as file:
                    lab.archive(file, 'Конфигурация MikroTik Lab')
                    self.send_headers(file.tell(), 'application/zip', attachment='mikrotik-lab.zip')
                    file.seek(0)
                    shutil.copyfileobj(file, self.wfile)
                return
            if method == 'POST':
                if self.headers.get_content_type() not in ('application/zip', 'application/octet-stream'):
                    raise RequestError('Выберите ZIP-архив конфигурации', 415)
                with lab.lock:
                    lab.require_stopped()
                    expected_graph = lab.graph
                try:
                    remaining = int(self.headers.get('Content-Length', '0'))
                except ValueError:
                    remaining = 0
                if not 0 < remaining <= MAX_ARCHIVE:
                    raise RequestError(f'Некорректный размер архива, максимум {MAX_ARCHIVE // 1024**3} ГиБ', 413)
                self.connection.settimeout(45)
                with tempfile.TemporaryFile(dir=lab.state) as file:
                    while remaining:
                        block = self.rfile.read(min(remaining, 1024**2))
                        if not block:
                            raise RequestError('Загрузка архива прервана')
                        file.write(block)
                        remaining -= len(block)
                    file.seek(0)
                    lab.restore(file, allow_legacy=self.headers.get('X-Allow-Legacy-Archive') == '1',
                                expected_graph=expected_graph)
                self.json_reply(lab.snapshot(include_scripts=False))
                return
        if path == '/api/configurations':
            if method == 'GET':
                self.json_reply(lab.list_configurations())
                return
            if method == 'POST':
                data = self.read_json()
                self.json_reply(lab.save_configuration(data.get('name'), data.get('folder', '')), 201)
                return
        if path == '/api/configurations/folders':
            if method == 'POST':
                data = self.read_json()
                self.json_reply(lab.create_configuration_folder(data.get('parent', ''), data.get('name')), 201)
                return
            if method == 'PATCH':
                data = self.read_json()
                self.json_reply(lab.rename_configuration_folder(data.get('folder'), data.get('name')))
                return
            if method == 'DELETE':
                lab.delete_configuration_folder(self.read_json().get('folder'))
                self.json_reply({})
                return
        entry = re.fullmatch(r'/api/configurations/([0-9a-f]{24})(/load)?', path)
        if entry:
            identifier, load = entry.groups()
            folder = parse_qs(urlsplit(self.path).query).get('folder', [''])[0]
            if method == 'GET' and not load:
                self.json_reply(lab.preview_configuration(identifier, folder))
                return
            if method == 'PATCH' and not load:
                data = self.read_json()
                update = (lab.rename_configuration(identifier, folder, data['name']) if 'name' in data
                          else lab.move_configuration(identifier, folder, data.get('folder')))
                self.json_reply(update)
                return
            if method == 'POST' and load:
                options = self.read_json()
                lab.load_configuration(identifier, folder, allow_legacy=options.get('allowLegacy') is True)
                self.json_reply(lab.snapshot(include_scripts=False))
                return
            if method == 'DELETE' and not load:
                self.read_json()
                lab.delete_configuration(identifier, folder)
                self.json_reply({})
                return
        raise RequestError('Операция не найдена', 404)

    def images_request(self, lab, path, method):
        if method != 'GET' and self.headers.get('Sec-Fetch-Site') == 'cross-site':
            raise RequestError('Запрос с другого сайта отклонён', 403)
        if path == '/api/images' and method == 'GET':
            force = parse_qs(urlsplit(self.path).query).get('refresh', ['0'])[0] == '1'
            state = lab.images.list_state(used_images=lab.used_images(), force_feeds=force)
            state['extraPackages'] = lab.images.list_extra_packages()
            self.json_reply(state)
            return
        if path == '/api/images/packages/download' and method == 'POST':
            data = self.read_json()
            lab.images.ensure_extra_packages(data.get('version', ''))
            state = lab.images.list_state(used_images=lab.used_images())
            state['extraPackages'] = lab.images.list_extra_packages()
            self.json_reply(state)
            return
        if path == '/api/images/download' and method == 'POST':
            data = self.read_json()
            entry = lab.images.start_download(data.get('version', ''), data.get('channel', ''))
            self.json_reply(entry, 202)
            return
        if path == '/api/images/vendor-download' and method == 'POST':
            data = self.read_json()
            entry = lab.images.start_vendor_download(data.get('id', ''))
            self.json_reply(entry, 202)
            return
        if path == '/api/images/download/cancel' and method == 'POST':
            data = self.read_json()
            lab.images.cancel_download(data.get('id', ''))
            self.json_reply(lab.images.list_state(used_images=lab.used_images()))
            return
        if path == '/api/images/default' and method == 'POST':
            data = self.read_json()
            lab.images.set_default(data.get('id', ''))
            self.json_reply(lab.images.list_state(used_images=lab.used_images()))
            return
        if path == '/api/images/upload' and method == 'POST':
            try:
                size = int(self.headers.get('Content-Length', '0'))
            except ValueError:
                size = 0
            filename = unquote(self.headers.get('X-Filename', 'custom-chr.img'))
            self.connection.settimeout(120)
            meta = lab.images.upload_image(self.rfile, size, filename)
            self.json_reply(meta, 201)
            return
        img_match = re.fullmatch(r'/api/images/([A-Za-z0-9._-]+)', path)
        if img_match and method == 'DELETE':
            self.read_json()
            with lab.lock:
                lab.images.delete_image(img_match[1], used_images=lab.used_images())
            self.json_reply(lab.images.list_state(used_images=lab.used_images()))
            return
        raise RequestError('Операция с прошивками не найдена', 404)

    def mcp_api_request(self, lab, path, method, current_user):
        if method != 'GET' and self.headers.get('Sec-Fetch-Site') == 'cross-site':
            raise RequestError('Запрос с другого сайта отклонён', 403)
        if path == '/api/mcp' and method != 'GET' and current_user['role'] != 'admin':
            raise AuthError('Для настроек MCP требуется администратор', 403)
        if path == '/api/mcp' and method == 'PATCH':
            data = self.read_json()
            try:
                lab.mcp.update_config(enabled=data.get('enabled'), require_auth=data.get('require_auth'))
            except ValueError as exc:
                raise RequestError(str(exc)) from exc
        elif path == '/api/mcp/token' and method == 'POST':
            if current_user['role'] != 'admin':
                raise AuthError('Для обновления токена требуется администратор', 403)
            self.read_json()
            lab.mcp.regenerate_token()
        elif path != '/api/mcp' or method != 'GET':
            raise RequestError('Операция MCP не найдена', 404)

        cfg = lab.mcp.get_config()
        gw_tools = lab.gateway.list_tools() if lab.gateway.is_ready() else []
        self.json_reply({
            'enabled': cfg['enabled'],
            'require_auth': cfg['require_auth'],
            **({'token': cfg['token']} if current_user['role'] == 'admin' else {}),
            'gatewayReady': lab.gateway.is_ready(),
            'gatewayToolsCount': len(gw_tools),
            'gatewayDashboardUrl': '/gateway/dashboard' if lab.gateway.is_ready() else None,
        })

    def mcp_protocol_request(self, lab, path, method):
        query = parse_qs(urlsplit(self.path).query)
        cfg = lab.mcp.get_config()
        if not cfg['enabled']:
            self.json_reply({'error': 'MCP-сервер выключен'}, 503)
            return
        authorization = self.headers.get('Authorization', '')
        token = authorization[7:].strip() if authorization.lower().startswith('bearer ') else query.get('token', [''])[0]
        user_role = None
        if token and secrets.compare_digest(token.encode(), cfg['token'].encode()):
            owner = ('token', hashlib.sha256(token.encode()).digest())
        else:
            user, csrf, auth_type = lab.auth.authenticate_request(self.headers)
            if user:
                if auth_type == 'cookie':
                    sent_csrf = self.headers.get('X-CSRF-Token', '')
                    if method != 'GET' and (not csrf or not hmac.compare_digest(sent_csrf.encode(), csrf.encode())):
                        self.json_reply({'error': 'Неверный CSRF-токен. Обновите страницу.'}, 403)
                        return
                    owner = ('account', user['id'], csrf)
                else:
                    owner = ('account', user['id'], hashlib.sha256(token.encode()).digest())
                user_role = user['role']
            elif token or cfg['require_auth']:
                self.json_reply({'error': 'Требуется действующий токен MCP или сессия панели'}, 401)
                return
            else:
                owner = ('anonymous',)
                user_role = 'viewer'
        if self.headers.get('Sec-Fetch-Site') == 'cross-site':
            self.json_reply({'error': 'Запрос MCP с другого сайта отклонён'}, 403)
            return
        if path == '/mcp':
            if method == 'DELETE':
                self.send_response(204)
                self.end_headers()
                return
            if method == 'GET':
                self.json_reply({
                    'name': 'mikrotik-lab-mcp',
                    'version': '1.0.0',
                    'transport': ['streamable-http', 'sse'],
                    'sse': '/mcp/sse',
                })
                return
            if method != 'POST':
                self.json_reply({'error': 'Method not allowed'}, 405)
                return
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if not 0 < size <= 1024 * 1024:
                    raise ValueError()
                payload = json.loads(self.rfile.read(size))
            except ValueError:
                self.json_reply({'jsonrpc': '2.0', 'id': None, 'error': {'code': -32700, 'message': 'Parse error'}}, 400)
                return
            reply = lab.mcp.handle_rpc(payload, user_role=user_role)
            if reply is None:
                self.send_response(202)
                self.end_headers()
            else:
                self.json_reply(reply, 200)
            return
        if path == '/mcp/sse' and method == 'GET':
            session_id, msg_queue = lab.mcp.open_sse_session(owner=owner)
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream; charset=utf-8')
            self.send_header('Cache-Control', 'no-cache')
            self.send_header('Connection', 'keep-alive')
            self.end_headers()
            try:
                endpoint = f'/mcp/messages?sessionId={session_id}'
                if owner[0] == 'token' and not authorization:
                    endpoint += '&' + urlencode({'token': token})
                self.wfile.write(f'event: endpoint\ndata: {endpoint}\n\n'.encode())
                self.wfile.flush()
                while not lab.closing.is_set():
                    try:
                        msg = msg_queue.get(timeout=15)
                    except queue.Empty:
                        self.wfile.write(b': keepalive\n\n')
                        self.wfile.flush()
                        continue
                    data = json.dumps(msg, ensure_ascii=False)
                    self.wfile.write(f'event: message\ndata: {data}\n\n'.encode())
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                lab.mcp.close_sse_session(session_id)
            return
        if path == '/mcp/messages' and method == 'POST':
            session_id = query.get('sessionId', [''])[0]
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if not 0 < size <= 1024 * 1024:
                    raise ValueError()
                payload = json.loads(self.rfile.read(size))
            except ValueError:
                self.json_reply({'error': 'Invalid JSON'}, 400)
                return
            status = lab.mcp.post_sse_message(session_id, payload, owner=owner, user_role=user_role)
            if status is None:
                self.json_reply({'error': 'SSE session not found'}, 404)
                return
            if status is False:
                self.json_reply({'error': 'SSE queue full'}, 429)
                return
            self.send_response(202)
            self.end_headers()
            return
        self.json_reply({'error': 'Not found'}, 404)

    def dispatch(self, method):
        path = urlsplit(self.path).path
        lab = self.server.lab
        ip = self._client_ip()
        try:
            # Public static assets & health/auth endpoints
            static_files = {
                '/': 'index.html', '/style.css': 'style.css', '/app.js': 'app.js',
                '/canvas_actions.js': 'canvas_actions.js', '/dialogs_lab.js': 'dialogs_lab.js',
                '/atlas_audit.js': 'atlas_audit.js', '/design_auth.js': 'design_auth.js', '/racks.js': 'racks.js',
                '/favicon.svg': 'favicon.svg', '/vendor/xterm.js': 'vendor/xterm.js',
                '/vendor/xterm.css': 'vendor/xterm.css',
            }
            if method == 'GET' and path in static_files:
                file = ASSET / 'ui' / static_files[path]
                self.reply(file.read_bytes(), mimetypes.guess_type(file)[0])
                return
            if method == 'GET' and path == '/api/health':
                health = {'ok': True, 'setupRequired': not lab.auth.has_users(), 'gatewayReady': lab.gateway.is_ready()}
                if lab.build.get('revision'):
                    health['revision'] = lab.build['revision']
                    health['gatewaySha256'] = lab.build.get('gatewaySha256')
                self.json_reply(health)
                return
            # Public guest share link endpoints (no login required)
            share_m = re.fullmatch(r'/api/share/([A-Za-z0-9_-]{8,64})(?:/(comments))?', path)
            if share_m:
                stoken = share_m[1]
                if method == 'GET' and share_m[2] is None:
                    self.json_reply(lab.ws.get_shared_view(stoken, lab.guest_graph, real_mgr=lab.real))
                    return
                if method == 'POST' and share_m[2] == 'comments':
                    data = self.read_json()
                    c = lab.ws.add_share_comment(stoken, data, ip=ip)
                    self.json_reply({'comment': c}, 201)
                    return
                raise RequestError('Операция по ссылке не найдена', 404)
            if path == '/api/models' and method == 'GET' and parse_qs(urlsplit(self.path).query).get('share'):
                # Allow guest share view to load hardware specs catalog
                stoken = parse_qs(urlsplit(self.path).query)['share'][0]
                lab.ws.get_shared_view(stoken, lab.guest_graph, real_mgr=lab.real)
                self.json_reply({
                    'models': list(MIKROTIK_MODELS.values()),
                    'vendorModels': list(VENDOR_MODELS.values()),
                    'designModels': list(DESIGN_MODELS.values()),
                })
                return
            if path == '/mcp' or path.startswith('/mcp/'):
                self.mcp_protocol_request(lab, path, method)
                return
            if path == '/api/auth/status' and method == 'GET':
                user, csrf, _ = lab.auth.authenticate_request(self.headers)
                self.json_reply({
                    'setupRequired': not lab.auth.has_users(),
                    'authenticated': bool(user),
                    'user': user,
                    'csrfToken': csrf,
                    'roles': ROLE_LABELS,
                })
                return
            if path == '/api/auth/setup' and method == 'POST':
                data = self.read_json()
                user, sid, csrf = lab.auth.setup_initial_admin(
                    data.get('username', 'admin'), data.get('password', ''),
                    data.get('displayName', ''), data.get('email', ''), ip=ip,
                )
                self.json_reply(
                    {'user': user, 'csrfToken': csrf, 'setupRequired': False, 'authenticated': True},
                    extra_headers=[self._session_cookie_header(sid)],
                )
                return
            if path == '/api/auth/login' and method == 'POST':
                data = self.read_json()
                user, sid, csrf = lab.auth.login(data.get('username', ''), data.get('password', ''), ip=ip)
                self.json_reply(
                    {'user': user, 'csrfToken': csrf, 'authenticated': True},
                    extra_headers=[self._session_cookie_header(sid)],
                )
                return
            if path == '/api/auth/logout' and method == 'POST':
                raw_cookie = self.headers.get('Cookie') or ''
                jar = http.cookies.SimpleCookie()
                try:
                    jar.load(raw_cookie)
                except http.cookies.CookieError:
                    pass
                morsel = jar.get('nf_session')
                if morsel and morsel.value:
                    lab.auth.logout(morsel.value, ip=ip)
                self.json_reply({'ok': True}, extra_headers=[self._session_cookie_header('', clear=True)])
                return

            # Authenticated & RBAC-checked area
            qs_map = parse_qs(urlsplit(self.path).query)
            scope = (self.headers.get('X-Workspace') or (qs_map.get('scope') or ['shared'])[0] or 'shared').strip().lower()
            if scope not in ('shared', 'personal', 'real'):
                raise RequestError('Неизвестное рабочее пространство')
            personal_graph_route = scope == 'personal' and path.startswith(WORKSPACE_GRAPH_ROUTES)
            if personal_graph_route:
                # Every authenticated user owns their isolated personal graph
                user, csrf, auth_type = lab.auth.authenticate_request(self.headers)
                if not lab.auth.has_users():
                    raise AuthError('Требуется первичная настройка администратора', 401)
                if not user:
                    raise AuthError('Требуется авторизация', 401)
                if method != 'GET' and auth_type == 'cookie':
                    sent_csrf = self.headers.get('X-CSRF-Token') or ''
                    if not csrf or not hmac.compare_digest(sent_csrf, csrf):
                        raise AuthError('Неверный CSRF-токен. Обновите страницу.', 403)
                current_user = user
            else:
                current_user = self._check_auth(lab, path, method)
            if scope != 'shared' and (path in ('/api/lab/archive', '/api/configurations')
                                      or path.startswith('/api/configurations/')):
                raise AuthError('Архивы и проекты доступны только в «Общем» стенде.', 403)

            if path == '/api/design/racks':
                if method not in ('GET', 'POST'):
                    raise RequestError('Операция со стойками недоступна', 405)
                request = self.read_json() if method == 'POST' else None
                try:
                    if scope == 'personal':
                        result = lab.ws.rack_view(current_user['id'], request)
                    elif scope == 'real':
                        result = lab.real.rack_view(request)
                    else:
                        result = lab.rack_view(request)
                except ValueError as exc:
                    raise RequestError(str(exc)) from exc
                self.json_reply(result)
                return

            # Share links management
            if path == '/api/shares' and method == 'GET':
                self.json_reply({'shares': lab.ws.list_shares(current_user)})
                return
            if path == '/api/shares' and method == 'POST':
                data = self.read_json()
                created_share = lab.ws.create_share(current_user, data)
                lab.auth.record_audit(current_user['username'], 'share_create', created_share['title'], ip=ip)
                self.json_reply({'share': created_share, 'shares': lab.ws.list_shares(current_user)}, 201)
                return
            sm_del = re.fullmatch(r'/api/shares/([A-Za-z0-9_-]{8,64})', path)
            if sm_del and method == 'DELETE':
                lab.ws.delete_share(sm_del[1], current_user)
                self.json_reply({'ok': True, 'shares': lab.ws.list_shares(current_user)})
                return
            sm_c = re.fullmatch(r'/api/shares/([A-Za-z0-9_-]{8,64})/comments(?:/([A-Za-z0-9_-]+))?', path)
            if sm_c:
                stoken, cid = sm_c[1], sm_c[2]
                if method == 'GET' and cid is None:
                    view = lab.ws.get_shared_view(stoken, lab.graph, real_mgr=lab.real)
                    self.json_reply({'comments': view['comments'], 'share': view['share']})
                    return
                if method == 'PATCH' and cid:
                    data = self.read_json()
                    upd = lab.ws.update_share_comment(stoken, cid, data, current_user)
                    self.json_reply({'comment': upd})
                    return
                if method == 'DELETE' and cid:
                    lab.ws.delete_share_comment(stoken, cid, current_user)
                    self.json_reply({'ok': True})
                    return

            # Real production network endpoints & workspace
            if path == '/api/real/poll' and method == 'POST':
                data = self.read_json(allow_empty=True)
                slot = data.get('slot') if isinstance(data.get('slot'), int) else None
                monitoring = not lab.auth.has_min_role(current_user, 'engineer')
                self.json_reply(lab.real.poll_now(slot, monitoring=monitoring))
                return
            if path == '/api/real/cli' and method == 'POST':
                data = self.read_json()
                slot = int(data.get('slot') or 0)
                out = lab.real.run_cli(slot, data.get('command', ''),
                                       read_only=not lab.auth.has_min_role(current_user, 'engineer'))
                self.json_reply({'output': out})
                return
            if path == '/api/real/neighbors/add' and method == 'POST':
                data = self.read_json()
                slot = int(data.get('slot') or 0)
                self.json_reply(lab.real.add_neighbor_node(slot, data.get('neighbor') or {}))
                return
            if path == '/api/real/scan' and method == 'POST':
                data = self.read_json(allow_empty=True)
                if not lab.auth.has_min_role(current_user, 'engineer') and (
                    data.get('username') or data.get('password') or data.get('snmpCommunity') not in (None, '', 'public')
                ):
                    raise AuthError('Для сканирования с учётными данными требуется роль инженера', 403)
                self.json_reply(lab.real.scan_network(data))
                return
            if path == '/api/real/snmp-inspect' and method == 'POST':
                data = self.read_json()
                self.json_reply(lab.real.inspect_snmp_deep(
                    slot=data.get('slot'), host=data.get('host'),
                    community=data.get('community'), custom_oid=data.get('oid'),
                ))
                return
            if path == '/api/real/scan/apply' and method == 'POST':
                data = self.read_json()
                self.json_reply(lab.real.apply_discovered(data.get('items') or []))
                return
            rnb = re.fullmatch(r'/api/real/neighbors/(\d+)', path)
            if rnb and method == 'GET':
                self.json_reply({'neighbors': lab.real.discover_neighbors(int(rnb[1]))})
                return
            if path == '/api/real/clone-to-personal' and method == 'POST':
                self.read_json(allow_empty=True)
                lab.ws.clone_from_shared(current_user['id'], lab.real.snapshot(strip_access=True))
                self.json_reply(lab.ws.snapshot_user_graph(current_user['id']))
                return

            if scope == 'real':
                if method == 'GET' and path == '/api/lab':
                    monitoring = not lab.auth.has_min_role(current_user, 'engineer')
                    strip = not lab.auth.has_min_role(current_user, 'monitor')
                    self.json_reply(lab.real.snapshot(strip_access=strip, monitoring=monitoring))
                    return
                if method == 'PATCH' and path == '/api/lab/mode':
                    data = self.read_json()
                    self.json_reply(lab.real.set_ui_mode(data.get('uiMode')))
                    return
                if method == 'GET' and path == '/api/design/audit':
                    self.json_reply(run_design_audit(lab.real.get_graph()))
                    return
                if method == 'GET' and path == '/api/design/bom':
                    bom = build_design_bom(lab.real.get_graph())
                    if (qs_map.get('format') or ['json'])[0] == 'csv':
                        raw = bom['cablesCsv'].encode('utf-8-sig')
                        self.send_headers(len(raw), 'text/csv; charset=utf-8', attachment='real-cable-schedule.csv')
                        self.wfile.write(raw)
                        return
                    self.json_reply(bom)
                    return
                rgen = re.fullmatch(r'/api/nodes/(\d+)/generate-config', path)
                if method == 'GET' and rgen:
                    self.json_reply(self._generate_config(lab.real.get_graph(), int(rgen[1])))
                    return
                if method == 'POST' and path == '/api/nodes':
                    self.json_reply(lab.real.add_node(self.read_json()))
                    return
                if method == 'DELETE' and path == '/api/nodes':
                    self.json_reply(lab.real.delete_nodes(self.read_json().get('ids')))
                    return
                if method == 'PATCH' and path == '/api/nodes/positions':
                    self.json_reply(lab.real.move_nodes(self.read_json().get('positions')))
                    return
                rnode = re.fullmatch(r'/api/nodes/(\d+)(?:/(settings))?', path)
                if rnode:
                    slot = int(rnode[1])
                    if method == 'PATCH':
                        self.json_reply(lab.real.edit_node(slot, self.read_json()))
                        return
                    if method == 'DELETE' and rnode[2] is None:
                        self.json_reply(lab.real.delete_nodes([slot]))
                        return
                if method == 'POST' and path == '/api/links':
                    self.json_reply(lab.real.add_link(self.read_json()))
                    return
                rlink = re.fullmatch(r'/api/links/([A-Za-z0-9-]+)', path)
                if rlink and method == 'PATCH':
                    self.json_reply(lab.real.edit_link(rlink[1], self.read_json()))
                    return
                if rlink and method == 'DELETE':
                    self.json_reply(lab.real.delete_link(rlink[1]))
                    return
                if method == 'POST' and path == '/api/notes':
                    nt, snap = lab.real.add_note(self.read_json())
                    self.json_reply({'note': nt, **snap})
                    return
                rnote = re.fullmatch(r'/api/notes/([A-Za-z0-9_-]+)', path)
                if rnote and method == 'PATCH':
                    self.json_reply(lab.real.edit_note(rnote[1], self.read_json()))
                    return
                if rnote and method == 'DELETE':
                    self.json_reply(lab.real.delete_note(rnote[1]))
                    return
                if method == 'POST' and path == '/api/groups':
                    grp, snap = lab.real.add_group(self.read_json())
                    self.json_reply({'group': grp, **snap})
                    return
                rgrp = re.fullmatch(r'/api/groups/([A-Za-z0-9_-]+)', path)
                if rgrp and method == 'PATCH':
                    self.json_reply(lab.real.edit_group(rgrp[1], self.read_json()))
                    return
                if rgrp and method == 'DELETE':
                    self.json_reply(lab.real.delete_group(rgrp[1]))
                    return
                if path.startswith(WORKSPACE_GRAPH_ROUTES):
                    raise AuthError('Операция недоступна для реальной сети', 400)

            if path == '/api/workspace/clone-from-shared' and method == 'POST':
                self.read_json(allow_empty=True)
                lab.ws.clone_from_shared(current_user['id'], lab.graph)
                self.json_reply(lab.ws.snapshot_user_graph(current_user['id']))
                return

            # Personal workspace graph dispatch (isolated per user)
            if personal_graph_route:
                uid = current_user['id']
                if method == 'GET' and path == '/api/lab':
                    self.json_reply(lab.ws.snapshot_user_graph(uid))
                    return
                if method == 'GET' and path == '/api/design/audit':
                    self.json_reply(run_design_audit(lab.ws.get_user_graph(uid)))
                    return
                if method == 'GET' and path == '/api/design/bom':
                    bom = build_design_bom(lab.ws.get_user_graph(uid))
                    if (qs_map.get('format') or ['json'])[0] == 'csv':
                        raw = bom['cablesCsv'].encode('utf-8-sig')
                        self.send_headers(len(raw), 'text/csv; charset=utf-8', attachment='cable-schedule.csv')
                        self.wfile.write(raw)
                        return
                    self.json_reply(bom)
                    return
                pgen = re.fullmatch(r'/api/nodes/(\d+)/generate-config', path)
                if method == 'GET' and pgen:
                    self.json_reply(self._generate_config(lab.ws.get_user_graph(uid), int(pgen[1])))
                    return
                if method == 'PATCH' and path == '/api/lab/mode':
                    data = self.read_json()
                    g = lab.ws.get_user_graph(uid)
                    g['uiMode'] = data.get('uiMode') if data.get('uiMode') in ('lab', 'design') else 'design'
                    lab.ws.save_user_graph(uid, g)
                    self.json_reply(lab.ws.snapshot_user_graph(uid))
                    return
                if method == 'POST' and path == '/api/nodes':
                    self.json_reply(lab.ws.personal_add_node(uid, self.read_json()))
                    return
                if method == 'DELETE' and path == '/api/nodes':
                    self.json_reply(lab.ws.personal_delete_nodes(uid, self.read_json().get('ids')))
                    return
                if method == 'PATCH' and path == '/api/nodes/positions':
                    self.json_reply(lab.ws.personal_move_nodes(uid, self.read_json().get('positions')))
                    return
                pnode = re.fullmatch(r'/api/nodes/(\d+)(?:/(settings))?', path)
                if pnode:
                    slot = int(pnode[1])
                    if method == 'PATCH':
                        self.json_reply(lab.ws.personal_edit_node(uid, slot, self.read_json()))
                        return
                    if method == 'DELETE' and pnode[2] is None:
                        self.json_reply(lab.ws.personal_delete_nodes(uid, [slot]))
                        return
                if method == 'POST' and path == '/api/links':
                    self.json_reply(lab.ws.personal_add_link(uid, self.read_json()))
                    return
                plink = re.fullmatch(r'/api/links/([A-Za-z0-9-]+)', path)
                if plink and method == 'PATCH':
                    self.json_reply(lab.ws.personal_edit_link(uid, plink[1], self.read_json()))
                    return
                if plink and method == 'DELETE':
                    self.json_reply(lab.ws.personal_delete_link(uid, plink[1]))
                    return
                if method == 'POST' and path == '/api/notes':
                    nt, snap = lab.ws.personal_add_note(uid, self.read_json())
                    self.json_reply({'note': nt, **snap})
                    return
                pnote = re.fullmatch(r'/api/notes/([A-Za-z0-9_-]+)', path)
                if pnote and method == 'PATCH':
                    self.json_reply(lab.ws.personal_edit_note(uid, pnote[1], self.read_json()))
                    return
                if pnote and method == 'DELETE':
                    self.json_reply(lab.ws.personal_delete_note(uid, pnote[1]))
                    return
                if method == 'POST' and path == '/api/groups':
                    grp, snap = lab.ws.personal_add_group(uid, self.read_json())
                    self.json_reply({'group': grp, **snap})
                    return
                pgroup = re.fullmatch(r'/api/groups/([A-Za-z0-9_-]+)', path)
                if pgroup and method == 'PATCH':
                    self.json_reply(lab.ws.personal_edit_group(uid, pgroup[1], self.read_json()))
                    return
                if pgroup and method == 'DELETE':
                    self.json_reply(lab.ws.personal_delete_group(uid, pgroup[1]))
                    return
                raise AuthError('Операция недоступна в личном графе', 403)

            if path == '/api/auth/password' and method == 'POST':
                data = self.read_json()
                lab.auth.change_own_password(current_user['id'], data.get('currentPassword', ''), data.get('newPassword', ''), ip=ip)
                self.json_reply({'ok': True})
                return
            if path == '/api/auth/token' and method == 'POST':
                self.read_json(allow_empty=True)
                self.json_reply(lab.auth.rotate_api_token(current_user['id'], ip=ip))
                return

            # Users & Roles management (admin)
            if path == '/api/users' and method == 'GET':
                self.json_reply({'users': lab.auth.list_users(), 'roles': ROLE_LABELS})
                return
            if path == '/api/users' and method == 'POST':
                data = self.read_json()
                created = lab.auth.create_user(data, actor=current_user['username'], ip=ip)
                self.json_reply({'user': created, 'users': lab.auth.list_users()}, 201)
                return
            um = re.fullmatch(r'/api/users/([a-f0-9]{6,32})', path)
            if um and method == 'PATCH':
                data = self.read_json()
                updated = lab.auth.update_user(um[1], data, current_user, ip=ip)
                self.json_reply({'user': updated, 'users': lab.auth.list_users()})
                return
            if um and method == 'DELETE':
                lab.auth.delete_user(um[1], current_user, ip=ip)
                self.json_reply({'ok': True, 'users': lab.auth.list_users()})
                return

            # Audit log (admin)
            if path == '/api/audit-log' and method == 'GET':
                self.json_reply({'events': lab.auth.list_audit(120)})
                return

            # Notifications SMTP & Telegram (admin)
            if path == '/api/notifications' and method == 'GET':
                self.json_reply(lab.notifier.get_public_config())
                return
            if path == '/api/notifications' and method == 'PATCH':
                data = self.read_json()
                cfg = lab.notifier.update_config(data)
                lab.auth.record_audit(current_user['username'], 'notifications_update', '', ip=ip)
                self.json_reply(cfg)
                return
            if path == '/api/notifications/test' and method == 'POST':
                data = self.read_json()
                res = lab.notifier.send_test(data.get('channel', ''))
                self.json_reply(res)
                return

            # Built-in AI assistant (any OpenAI-compatible provider -> local MCP)
            if path == '/api/ai/config' and method == 'GET':
                self.json_reply(lab.ai.get_public_config())
                return
            if path == '/api/ai/config' and method == 'PATCH':
                data = self.read_json()
                cfg = lab.ai.update_config(data)
                lab.auth.record_audit(current_user['username'], 'ai_config_update', f"{cfg.get('provider')}:{cfg.get('model')}", ip=ip)
                self.json_reply(cfg)
                return
            if path == '/api/ai/test' and method == 'POST':
                self.read_json(allow_empty=True)
                self.json_reply(lab.ai.test_connection())
                return
            if path == '/api/ai/confirm' and method == 'POST':
                token = self.read_json().get('id')
                try:
                    result = lab.ai.confirm(token, current_user, scope)
                except AuthError:
                    lab.auth.record_audit(current_user['username'], 'ai_change', scope, ip=ip, ok=False)
                    raise
                if not result['duplicate']:
                    lab.auth.record_audit(current_user['username'], 'ai_change', f"{scope} {result['tool']}", ip=ip)
                self.json_reply(result)
                return
            if path == '/api/ai/chat' and method == 'POST':
                data = self.read_json(limit=256 * 1024)
                try:
                    res = lab.ai.chat(data.get('messages'), user_role=current_user['role'],
                                      scope=scope, user_id=current_user['id'], request_id=data.get('requestId'))
                except RuntimeError as exc:
                    self.json_reply({'error': str(exc)}, 502)
                    return
                self.json_reply(res)
                return

            if path == '/gateway' or path.startswith('/gateway/'):
                sub = '/' + path[len('/gateway/'):] if path.startswith('/gateway/') else '/dashboard'
                if urlsplit(self.path).query:
                    sub += '?' + urlsplit(self.path).query
                body = None
                if method != 'GET':
                    clen = int(self.headers.get('Content-Length', '0') or '0')
                    body = self.rfile.read(clen) if clen > 0 else b''
                st, ctype, raw = lab.gateway.proxy_dashboard(sub, method, self.headers, body)
                self.reply(raw, ctype, status=st)
                return
            if path == '/api/configs' and method == 'GET':
                self.json_reply({'configs': lab.list_configs()})
                return
            if path == '/api/models' and method == 'GET':
                self.json_reply({
                    'models': list(MIKROTIK_MODELS.values()),
                    'vendorModels': list(VENDOR_MODELS.values()),
                    'designModels': list(DESIGN_MODELS.values()),
                })
                return
            if path == '/api/images' or path.startswith('/api/images/'):
                self.images_request(lab, path, method)
                return
            if path == '/api/mcp' or path.startswith('/api/mcp/'):
                self.mcp_api_request(lab, path, method, current_user)
                return
            if path == '/api/lab/archive' or path == '/api/configurations' or path.startswith('/api/configurations/'):
                self.archive_request(lab, path, method)
                return
            if method == 'GET':
                if path == '/api/lab':
                    inc_scripts = ((qs_map.get('scripts') or [''])[0] == '1'
                                   and lab.auth.has_min_role(current_user, 'operator'))
                    self.json_reply(lab.snapshot(include_scripts=inc_scripts))
                    return
                scr_match = re.fullmatch(r'/api/nodes/(\d+)/script', path)
                if scr_match:
                    self.json_reply(lab.script_state(int(scr_match[1])))
                    return
                if path == '/api/lab/audit':
                    self.json_reply(run_network_audit(lab))
                    return
                if path == '/api/design/audit':
                    self.json_reply(run_design_audit(lab.graph))
                    return
                if path == '/api/design/bom':
                    bom = build_design_bom(lab.graph)
                    fmt = parse_qs(urlsplit(self.path).query).get('format', ['json'])[0]
                    if fmt == 'csv':
                        raw = bom['cablesCsv'].encode('utf-8-sig')
                        self.send_headers(len(raw), 'text/csv; charset=utf-8', attachment='cable-schedule.csv')
                        self.wfile.write(raw)
                        return
                    self.json_reply(bom)
                    return
                gen_match = re.fullmatch(r'/api/nodes/(\d+)/generate-config', path)
                if gen_match:
                    with lab.lock:
                        slot = int(gen_match[1])
                        res = self._generate_config(lab.graph, slot)
                        if lab.lookup(slot).get('kind', 'router') == 'router':
                            res['scriptRevision'] = lab.script_state(slot)['revision']
                    self.json_reply(res)
                    return
                if path == '/api/lab/diff':
                    qs = parse_qs(urlsplit(self.path).query)
                    try:
                        sa = int(qs.get('a', [''])[0])
                        sb = int(qs.get('b', [''])[0])
                    except ValueError as exc:
                        raise RequestError('Укажите два корректных устройства (?a=ID&b=ID)') from exc
                    self.json_reply(lab.compare_configs(sa, sb))
                    return
                snap_match = re.fullmatch(r'/api/nodes/(\d+)/snapshots', path)
                if snap_match:
                    self.json_reply(lab.list_node_snapshots(int(snap_match[1])))
                    return
                pcap_match = re.fullmatch(r'/api/links/([A-Za-z0-9-]+)/pcap', path)
                if pcap_match:
                    link_id = pcap_match[1]
                    raw = lab.fabric.call(lab.fabric.export_pcap(link_id))
                    self.send_headers(len(raw), 'application/vnd.tcpdump.pcap', attachment=f'capture-{link_id}.pcap')
                    self.wfile.write(raw)
                    return
                packets_match = re.fullmatch(r'/api/links/([A-Za-z0-9-]+)/packets', path)
                if packets_match:
                    link_id = packets_match[1]
                    target_link = next((l for l in lab.graph['links'] if l['id'] == link_id), None)
                    if not target_link:
                        raise RequestError('Соединение не найдено', 404)
                    res = lab.fabric.call(lab.fabric.recent_packets(link_id, [tuple(target_link['a']), tuple(target_link['b'])]))
                    self.json_reply(res)
                    return
                if path == '/api/credentials':
                    self.json_reply(lab.all_credentials())
                    return
                if path == '/api/export.zip':
                    raw = lab.export_all()
                    self.send_headers(len(raw), 'application/zip', attachment=f'mikrotik-lab-configs-{time.strftime("%Y%m%d-%H%M")}.zip')
                    self.wfile.write(raw)
                    return
                export_match = re.fullmatch(r'/api/nodes/(\d+)/export', path)
                if export_match:
                    mode = parse_qs(urlsplit(self.path).query).get('mode', ['lab'])[0]
                    if mode == 'production':
                        self.json_reply(lab.export_production_config(int(export_match[1])))
                        return
                    fname, text = lab.export_config(int(export_match[1]))
                    raw = text.encode('utf-8')
                    self.send_headers(len(raw), 'text/plain; charset=utf-8', attachment=fname)
                    self.wfile.write(raw)
                    return
                capsman_match = re.fullmatch(r'/api/nodes/(\d+)/capsman', path)
                if capsman_match:
                    slot = int(capsman_match[1])
                    item = lab.lookup(slot)
                    if item.get('kind', 'router') != 'router' or lab.status(slot) != 'running':
                        raise RequestError('Запустите маршрутизатор CHR для управления CAPsMAN', 409)
                    creds = lab.credentials(slot)
                    self.json_reply(get_wifi_state(lab.mcp._rest_call, slot, creds['username'], creds['password']))
                    return
                files = {'/': 'index.html', '/style.css': 'style.css', '/app.js': 'app.js', '/favicon.svg': 'favicon.svg', '/vendor/xterm.js': 'vendor/xterm.js',
                         '/vendor/xterm.css': 'vendor/xterm.css'}
                if path not in files:
                    raise RequestError('Страница не найдена', 404)
                file = ASSET / 'ui' / files[path]
                self.reply(file.read_bytes(), mimetypes.guess_type(file)[0])
                return
            node = re.fullmatch(r'/api/nodes/(\d+)(?:/(start|stop|credentials|console|settings|terminal|cli|capsman|packages|snapshots))?', path)
            settings = method == 'PATCH' and node and node[2] == 'settings'
            grp = re.fullmatch(r'/api/groups/([A-Za-z0-9_-]+)(?:/(start|stop|clone))?', path)
            note_m = re.fullmatch(r'/api/notes/([A-Za-z0-9_-]+)', path)
            allow_empty = (
                (method == 'DELETE' and ((grp and grp[2] is None) or note_m))
                or (method == 'POST' and grp and grp[2] in ('start', 'stop', 'clone'))
                or (method == 'POST' and path in ('/api/lab/audit', '/api/lab/failover-test'))
            )
            data = self.read_json(MAX_SETTINGS_JSON if settings else MAX_JSON, allow_empty=bool(allow_empty))
            link = re.fullmatch(r'/api/links/([A-Za-z0-9-]+)(?:/(state|pcap))?', path)
            action = re.fullmatch(r'/api/lab/(start|stop)', path)
            if method == 'POST' and path == '/api/nodes':
                lab.add_node(data)
            elif method == 'PATCH' and path == '/api/lab/mode':
                lab.set_ui_mode(data.get('uiMode'))
            elif method == 'POST' and path == '/api/lab/audit':
                self.json_reply(run_network_audit(lab))
                return
            elif method == 'POST' and path == '/api/lab/audit/fix':
                try:
                    self.json_reply(apply_vlan_fix(lab, data.get('linkId', '')))
                except ValueError as exc:
                    raise RequestError(str(exc), 400) from exc
                return
            elif method == 'POST' and path == '/api/notes':
                self.json_reply({'note': lab.add_note(data), **lab.snapshot(include_scripts=False)})
                return
            elif method == 'PATCH' and note_m:
                lab.edit_note(note_m[1], data)
            elif method == 'DELETE' and note_m:
                lab.delete_note(note_m[1])
            elif method == 'POST' and path == '/api/lab/failover-test':
                pc_id = data.get('pcId')
                if pc_id is not None and type(pc_id) is not int:
                    raise RequestError('Некорректный идентификатор ПК')
                target = str(data.get('target') or '8.8.8.8').strip()
                if not re.fullmatch(r'[A-Za-z0-9.-]{1,64}', target):
                    raise RequestError('Некорректный адрес цели проверки')
                link_id = data.get('linkId') or None
                try:
                    self.json_reply(run_failover_test(lab, pc_slot=pc_id, target=target, link_id=link_id))
                except ValueError as exc:
                    raise RequestError(str(exc), 400) from exc
                return
            elif method == 'POST' and path == '/api/groups':
                self.json_reply({'group': lab.add_group(data), **lab.snapshot()})
                return
            elif method == 'PATCH' and grp and grp[2] is None:
                lab.edit_group(grp[1], data)
            elif method == 'DELETE' and grp and grp[2] is None:
                lab.delete_group(grp[1])
            elif method == 'POST' and grp and grp[2] in ('start', 'stop'):
                lab.power_group(grp[1], grp[2])
            elif method == 'POST' and grp and grp[2] == 'clone':
                self.json_reply({'group': lab.clone_group(grp[1], data), **lab.snapshot()})
                return
            elif method == 'DELETE' and path == '/api/nodes':
                lab.delete_nodes(data.get('ids'))
            elif method == 'POST' and path == '/api/nodes/power':
                lab.power_selected(data.get('ids'), data.get('action'))
            elif method == 'PATCH' and path == '/api/nodes/positions':
                lab.move_nodes(data.get('positions'))
            elif method == 'POST' and path == '/api/links':
                lab.update_link(data)
            elif method == 'POST' and action:
                getattr(lab, action[1])()
            elif method == 'DELETE' and link and link[2] is None:
                lab.update_link(link[1], delete=True)
            elif method == 'PATCH' and link and link[2] == 'state':
                lab.update_link_state(link[1], data)
            elif method == 'PATCH' and link and link[2] is None:
                lab.update_link_meta(link[1], data)
            elif method == 'POST' and link and link[2] == 'pcap':
                link_id = link[1]
                target_link = next((l for l in lab.graph['links'] if l['id'] == link_id), None)
                if not target_link:
                    raise RequestError('Соединение не найдено', 404)
                act = data.get('action', 'start')
                if act not in ('start', 'stop', 'clear'):
                    raise RequestError('Укажите start, stop или clear')
                res = lab.fabric.call(lab.fabric.capture_control(link_id, [tuple(target_link['a']), tuple(target_link['b'])], act))
                self.json_reply(res)
                return
            elif node:
                slot = int(node[1])
                if method == 'POST' and node[2] == 'capsman':
                    item = lab.lookup(slot)
                    if item.get('kind', 'router') != 'router' or lab.status(slot) != 'running':
                        raise RequestError('Запустите маршрутизатор CHR', 409)
                    creds = lab.credentials(slot)
                    try:
                        res = apply_wifi_action(lab.mcp._rest_call, slot, creds['username'], creds['password'], data)
                    except (ValueError, RuntimeError) as exc:
                        raise RequestError(str(exc)) from exc
                    self.json_reply(res)
                    return
                if method == 'POST' and node[2] == 'packages':
                    pkg = data.get('package', '')
                    self.json_reply(lab.install_package(slot, pkg))
                    return
                if method == 'POST' and node[2] == 'snapshots':
                    self.json_reply(lab.manage_node_snapshot(slot, data.get('action'), data.get('name')))
                    return
                if method in ('POST', 'DELETE') and node[2] == 'console':
                    self.json_reply(lab.console_session(slot, data, method))
                    return
                if method == 'POST' and node[2] == 'terminal':
                    self.json_reply(lab.pc_command(slot, data.get('command')))
                    return
                if method == 'POST' and node[2] == 'cli':
                    command = (data.get('command') or '').strip()
                    if not command or len(command) > 1024:
                        raise RequestError('Укажите команду RouterOS (до 1024 символов)')
                    item = lab.lookup(slot)
                    if item.get('kind', 'router') != 'router':
                        raise RequestError('RouterOS CLI доступен только для CHR')
                    if lab.status(slot) != 'running':
                        raise RequestError('Сначала запустите маршрутизатор')
                    creds = lab.credentials(slot)
                    try:
                        output = lab.mcp._ssh_exec(slot, creds['username'], creds['password'], command, timeout=20)
                    except (RuntimeError, subprocess.SubprocessError) as exc:
                        raise RequestError(f'SSH CLI недоступен: {exc}') from exc
                    self.json_reply({'command': command, 'output': output})
                    return
                if method == 'PATCH' and node[2] == 'settings':
                    lab.edit_node(slot, data)
                elif method == 'POST' and node[2] == 'credentials':
                    self.json_reply(lab.credentials(slot))
                    return
                elif method == 'POST' and node[2] in ('start', 'stop'):
                    getattr(lab, node[2])(slot)
                elif method == 'PATCH' and node[2] is None:
                    lab.move_node(slot, data)
                elif method == 'DELETE' and node[2] is None:
                    lab.delete_nodes([slot])
                else:
                    raise RequestError('Операция не найдена', 404)
            else:
                raise RequestError('Операция не найдена', 404)
            self.json_reply(lab.snapshot(include_scripts=False))
        except AuthError as exc:
            self.json_reply({'error': str(exc)}, exc.status)
        except RequestError as exc:
            self.json_reply({'error': str(exc)}, exc.status)
        except ImageError as exc:
            self.json_reply({'error': str(exc)}, exc.status)
        except ArchiveError as exc:
            self.json_reply({'error': str(exc)}, 400)
        except (BrokenPipeError, ConnectionResetError):
            return
        except (OSError, sqlite3.Error, subprocess.SubprocessError) as exc:
            self.log_error('Operation failed: %s', type(exc).__name__)
            self.json_reply({'error': 'Операцию не удалось завершить. Проверьте диск и журнал панели.'}, 500)

    def do_GET(self):
        self.dispatch('GET')

    def do_POST(self):
        self.dispatch('POST')

    def do_PATCH(self):
        self.dispatch('PATCH')

    def do_DELETE(self):
        self.dispatch('DELETE')

    def log_request(self, code='-', size='-'):
        path = urlsplit(self.path).path
        if path == '/mcp' or path.startswith('/mcp/'):
            self.log_message('"%s %s %s" %s %s', self.command, path, self.request_version, str(code), str(size))
        else:
            super().log_request(code, size)

    def log_message(self, fmt, *args):
        if not self.path.endswith('/console') and not (self.path.startswith(('/api/lab', '/api/images')) and self.command == 'GET'):
            super().log_message(fmt, *args)


