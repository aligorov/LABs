"""Authentication, RBAC, audit logging, and SMTP/Telegram notifications for NetForge Studio."""

from datetime import datetime, timezone
from email.message import EmailMessage
import hashlib
import hmac
import http.cookies
import json
import queue
import re
import secrets
import smtplib
import ssl
import threading
import time
import urllib.error
import urllib.request

USERNAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{1,31}$')
EMAIL_RE = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')
ROLES = ('admin', 'engineer', 'operator', 'monitor', 'viewer')
ROLE_LABELS = {
    'admin': 'Администратор',
    'engineer': 'Сетевой инженер',
    'operator': 'Оператор стенда',
    'monitor': 'Мониторинг (только реальная сеть)',
    'viewer': 'Наблюдатель (только чтение)',
}
ROLE_RANK = {'viewer': 1, 'monitor': 2, 'operator': 3, 'engineer': 4, 'admin': 5}
SESSION_TTL = 12 * 3600
MAX_AUDIT_EVENTS = 300
DEFAULT_NOTIFY_EVENTS = {
    'login_failed': True,
    'user_changed': True,
    'node_error': True,
    'node_recovered': True,
    'topology_changed': False,
    'power_action': False,
    'audit_alert': True,
}


class AuthError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _now_iso():
    return datetime.now(timezone.utc).isoformat()


def hash_password(password, salt_hex=None):
    """Hash password with stdlib scrypt (N=16384, r=8, p=1)."""
    if not isinstance(password, str) or len(password) < 6 or len(password) > 128:
        raise AuthError('Пароль должен содержать от 6 до 128 символов')
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode('utf-8'), salt=salt, n=16384, r=8, p=1, dklen=32)
    return f'scrypt${salt.hex()}${dk.hex()}'


def verify_password(password, stored_hash):
    if not isinstance(password, str) or not isinstance(stored_hash, str):
        return False
    parts = stored_hash.split('$')
    if len(parts) != 3 or parts[0] != 'scrypt':
        return False
    try:
        salt = bytes.fromhex(parts[1])
        expected = bytes.fromhex(parts[2])
        dk = hashlib.scrypt(password.encode('utf-8'), salt=salt, n=16384, r=8, p=1, dklen=32)
        return hmac.compare_digest(dk, expected)
    except ValueError:
        return False


class LoginRateLimiter:
    """Sliding-window brute-force limiter per client IP."""

    def __init__(self, max_attempts=8, window_sec=120):
        self.max_attempts = max_attempts
        self.window_sec = window_sec
        self.attempts = {}
        self.lock = threading.Lock()

    def check_allowed(self, ip):
        now = time.monotonic()
        with self.lock:
            hits = [t for t in self.attempts.get(ip, []) if now - t < self.window_sec]
            self.attempts[ip] = hits
            return len(hits) < self.max_attempts

    def record_failure(self, ip):
        now = time.monotonic()
        with self.lock:
            hits = [t for t in self.attempts.get(ip, []) if now - t < self.window_sec]
            hits.append(now)
            self.attempts[ip] = hits
            return len(hits)

    def clear(self, ip):
        with self.lock:
            self.attempts.pop(ip, None)


class NotificationManager:
    """Asynchronous SMTP (STARTTLS/SSL/Plain) and Telegram Bot API notifier."""

    def __init__(self, store):
        self.store = store
        self.lock = threading.Lock()
        self.cooldowns = {}
        self.queue = queue.Queue(maxsize=128)
        self.config = self.store.seed('notifications', self._default_config)
        self.history = self.store.seed('notification_history', lambda: [])
        self.worker = None
        self.closed = False

    @staticmethod
    def _default_config():
        return {
            'smtp': {
                'enabled': False,
                'host': '',
                'port': 587,
                'security': 'starttls',  # starttls | ssl | none
                'username': '',
                'password': '',
                'fromAddr': '',
                'toAddrs': '',
            },
            'telegram': {
                'enabled': False,
                'botToken': '',
                'chatId': '',
                'threadId': '',
            },
            'events': dict(DEFAULT_NOTIFY_EVENTS),
        }

    def get_public_config(self):
        with self.lock:
            smtp = dict(self.config.get('smtp', {}))
            tg = dict(self.config.get('telegram', {}))
            has_smtp_pw = bool(smtp.get('password'))
            has_tg_tok = bool(tg.get('botToken'))
            smtp['password'] = '********' if has_smtp_pw else ''
            smtp['hasPassword'] = has_smtp_pw
            tg['botToken'] = '********' if has_tg_tok else ''
            tg['hasBotToken'] = has_tg_tok
            return {
                'smtp': smtp,
                'telegram': tg,
                'events': {**DEFAULT_NOTIFY_EVENTS, **(self.config.get('events') or {})},
                'history': list(self.history[-30:]),
            }

    def update_config(self, data):
        with self.lock:
            cfg = json.loads(json.dumps(self.config))
            if isinstance(data.get('smtp'), dict):
                s = data['smtp']
                cur = cfg['smtp']
                if 'enabled' in s:
                    cur['enabled'] = bool(s['enabled'])
                if 'host' in s:
                    cur['host'] = str(s['host'] or '').strip()[:128]
                if 'port' in s:
                    try:
                        p = int(s['port'])
                    except (TypeError, ValueError) as exc:
                        raise AuthError('Некорректный порт SMTP') from exc
                    if not 1 <= p <= 65535:
                        raise AuthError('Порт SMTP должен быть от 1 до 65535')
                    cur['port'] = p
                if 'security' in s:
                    sec = str(s['security'] or 'starttls').lower()
                    if sec not in ('starttls', 'ssl', 'none'):
                        raise AuthError('Режим SMTP: starttls, ssl или none')
                    cur['security'] = sec
                if 'username' in s:
                    cur['username'] = str(s['username'] or '').strip()[:128]
                if 'password' in s and s['password'] not in (None, '********'):
                    cur['password'] = str(s['password'])
                if 'fromAddr' in s:
                    cur['fromAddr'] = str(s['fromAddr'] or '').strip()[:128]
                if 'toAddrs' in s:
                    cur['toAddrs'] = str(s['toAddrs'] or '').strip()[:512]
            if isinstance(data.get('telegram'), dict):
                t = data['telegram']
                cur = cfg['telegram']
                if 'enabled' in t:
                    cur['enabled'] = bool(t['enabled'])
                if 'botToken' in t and t['botToken'] not in (None, '********'):
                    cur['botToken'] = str(t['botToken'] or '').strip()[:128]
                if 'chatId' in t:
                    cur['chatId'] = str(t['chatId'] or '').strip()[:64]
                if 'threadId' in t:
                    cur['threadId'] = str(t['threadId'] or '').strip()[:32]
            if isinstance(data.get('events'), dict):
                ev = {**DEFAULT_NOTIFY_EVENTS, **(cfg.get('events') or {})}
                for k in DEFAULT_NOTIFY_EVENTS:
                    if k in data['events']:
                        ev[k] = bool(data['events'][k])
                cfg['events'] = ev
            self.store.set('notifications', cfg)
            self.config = cfg
        return self.get_public_config()

    def _record_history(self, channel, event, ok, detail):
        entry = {'ts': _now_iso(), 'channel': channel, 'event': event, 'ok': ok, 'detail': str(detail)[:240]}
        with self.lock:
            self.history.append(entry)
            if len(self.history) > 60:
                self.history = self.history[-60:]
            try:
                self.store.set('notification_history', self.history)
            except Exception:
                pass

    def _send_email_sync(self, subject, body, smtp_cfg=None):
        cfg = smtp_cfg or self.config.get('smtp', {})
        host = (cfg.get('host') or '').strip()
        port = int(cfg.get('port') or 587)
        security = cfg.get('security', 'starttls')
        to_list = [addr.strip() for addr in re.split(r'[,;\s]+', cfg.get('toAddrs') or '') if addr.strip()]
        if not host or not to_list:
            raise RuntimeError('Укажите SMTP-сервер и хотя бы один адрес получателя')
        from_addr = (cfg.get('fromAddr') or cfg.get('username') or f'netforge@{host}').strip()
        msg = EmailMessage()
        msg['Subject'] = subject
        msg['From'] = from_addr
        msg['To'] = ', '.join(to_list)
        msg.set_content(body)
        ctx = ssl.create_default_context()
        if security == 'ssl':
            with smtplib.SMTP_SSL(host, port, timeout=10, context=ctx) as client:
                if cfg.get('username'):
                    client.login(cfg['username'], cfg.get('password') or '')
                client.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=10) as client:
                client.ehlo()
                if security == 'starttls':
                    client.starttls(context=ctx)
                    client.ehlo()
                if cfg.get('username'):
                    client.login(cfg['username'], cfg.get('password') or '')
                client.send_message(msg)
        return f'Отправлено на {", ".join(to_list)}'

    def _send_telegram_sync(self, text, tg_cfg=None):
        cfg = tg_cfg or self.config.get('telegram', {})
        token = (cfg.get('botToken') or '').strip()
        chat_id = (cfg.get('chatId') or '').strip()
        if not token or not chat_id:
            raise RuntimeError('Укажите Bot Token и Chat ID Telegram')
        payload = {'chat_id': chat_id, 'text': text, 'disable_web_page_preview': True}
        if (cfg.get('threadId') or '').strip().isdigit():
            payload['message_thread_id'] = int(cfg['threadId'].strip())
        url = f'https://api.telegram.org/bot{token}/sendMessage'
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode('utf-8'),
            headers={'Content-Type': 'application/json', 'User-Agent': 'NetForge-Studio/1.0'},
            method='POST',
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                res = json.loads(resp.read().decode('utf-8'))
                if not res.get('ok'):
                    raise RuntimeError(res.get('description') or 'Telegram API returned ok=false')
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode('utf-8', errors='replace')[:200]
            raise RuntimeError(f'Telegram HTTP {exc.code}: {detail}') from exc
        return f'Доставлено в чат {chat_id}'

    def send_test(self, channel):
        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        subject = 'NetForge Studio — тестовое уведомление'
        body = f'NetForge Studio: проверка канала уведомлений ({now}). Связь работает.'
        with self.lock:
            smtp_cfg = dict(self.config.get('smtp', {}))
            tg_cfg = dict(self.config.get('telegram', {}))
        if channel == 'smtp':
            try:
                info = self._send_email_sync(subject, body, smtp_cfg)
                self._record_history('smtp', 'test', True, info)
                return {'ok': True, 'channel': 'smtp', 'detail': info}
            except Exception as exc:
                self._record_history('smtp', 'test', False, str(exc))
                return {'ok': False, 'channel': 'smtp', 'error': str(exc)}
        if channel == 'telegram':
            try:
                info = self._send_telegram_sync(f'✅ {subject}\n{body}', tg_cfg)
                self._record_history('telegram', 'test', True, info)
                return {'ok': True, 'channel': 'telegram', 'detail': info}
            except Exception as exc:
                self._record_history('telegram', 'test', False, str(exc))
                return {'ok': False, 'channel': 'telegram', 'error': str(exc)}
        raise AuthError('Укажите канал: smtp или telegram')

    def emit(self, event_key, title, message, dedup_key=None, cooldown_sec=60):
        with self.lock:
            events = {**DEFAULT_NOTIFY_EVENTS, **(self.config.get('events') or {})}
            if not events.get(event_key, False):
                return
            smtp_on = bool(self.config.get('smtp', {}).get('enabled'))
            tg_on = bool(self.config.get('telegram', {}).get('enabled'))
            if not smtp_on and not tg_on:
                return
            if dedup_key:
                now = time.monotonic()
                if now - self.cooldowns.get(dedup_key, 0.0) < cooldown_sec:
                    return
                self.cooldowns[dedup_key] = now
            if self.closed:
                return
            if self.worker is None:
                self.worker = threading.Thread(target=self._worker_loop, daemon=True)
                self.worker.start()
            try:
                self.queue.put_nowait((event_key, title, message))
            except queue.Full:
                pass

    def close(self):
        with self.lock:
            if self.closed:
                return
            self.closed = True
            if self.worker is None:
                return
            try:
                self.queue.put_nowait(None)
            except queue.Full:
                pass  # The worker checks closed before draining a full queue.
        self.worker.join(timeout=22)

    def _worker_loop(self):
        while True:
            task = self.queue.get()
            if task is None:
                break
            event_key, title, message = task
            with self.lock:
                if self.closed:
                    break
                smtp_cfg = dict(self.config.get('smtp', {}))
                tg_cfg = dict(self.config.get('telegram', {}))
            if smtp_cfg.get('enabled'):
                try:
                    info = self._send_email_sync(f'[NetForge Studio] {title}', message, smtp_cfg)
                    self._record_history('smtp', event_key, True, info)
                except Exception as exc:
                    self._record_history('smtp', event_key, False, str(exc))
            if tg_cfg.get('enabled'):
                try:
                    info = self._send_telegram_sync(f'🔔 {title}\n{message}', tg_cfg)
                    self._record_history('telegram', event_key, True, info)
                except Exception as exc:
                    self._record_history('telegram', event_key, False, str(exc))


class AuthManager:
    """User directory, RBAC, session cookies + CSRF, personal API tokens, and audit trail."""

    def __init__(self, store, notifier=None):
        self.store = store
        self.notifier = notifier
        self.lock = threading.RLock()
        self.limiter = LoginRateLimiter()
        self.users = self.store.seed('auth_users', lambda: [])
        self.sessions = self.store.seed('auth_sessions', lambda: {})
        self.audit = self.store.seed('auth_audit', lambda: [])
        self._prune_sessions_locked()

    def _save_users_locked(self):
        self.store.set('auth_users', self.users)

    def _save_sessions_locked(self):
        self.store.set('auth_sessions', self.sessions)

    def _prune_sessions_locked(self):
        now = time.time()
        expired = [sid for sid, s in self.sessions.items() if s.get('exp', 0) < now]
        for sid in expired:
            self.sessions.pop(sid, None)
        if expired:
            self._save_sessions_locked()

    def has_users(self):
        with self.lock:
            return len(self.users) > 0

    @staticmethod
    def _public_user(user):
        return {
            'id': user['id'],
            'username': user['username'],
            'displayName': user.get('displayName') or user['username'],
            'email': user.get('email') or '',
            'role': user['role'],
            'roleLabel': ROLE_LABELS.get(user['role'], user['role']),
            'disabled': bool(user.get('disabled')),
            'created': user.get('created'),
            'lastLogin': user.get('lastLogin'),
            'hasApiToken': bool(user.get('apiTokenHash')),
        }

    def record_audit(self, actor, action, target='', ip='', ok=True):
        entry = {
            'ts': _now_iso(),
            'user': actor or 'system',
            'action': str(action)[:64],
            'target': str(target)[:120],
            'ip': str(ip)[:48],
            'ok': bool(ok),
        }
        with self.lock:
            self.audit.append(entry)
            if len(self.audit) > MAX_AUDIT_EVENTS:
                self.audit = self.audit[-MAX_AUDIT_EVENTS:]
            try:
                self.store.set('auth_audit', self.audit)
            except Exception:
                pass

    def list_audit(self, limit=100):
        with self.lock:
            return list(reversed(self.audit[-limit:]))

    def setup_initial_admin(self, username, password, display_name='', email='', ip=''):
        with self.lock:
            if self.users:
                raise AuthError('Администратор уже настроен. Выполните вход.', 409)
            user = self._create_user_locked(username, password, 'admin', display_name or 'Администратор', email)
            sid, sess = self._create_session_locked(user)
        self.record_audit(user['username'], 'setup_admin', user['username'], ip=ip)
        return self._public_user(user), sid, sess['csrf']

    def reset_admin_cli(self, username, password):
        """CLI recovery: create or reset an admin user's password."""
        username = (username or 'admin').strip()
        if not USERNAME_RE.fullmatch(username):
            raise AuthError('Некорректное имя пользователя (2–32 символа: латиница, цифры, ._-)')
        pw_hash = hash_password(password)
        with self.lock:
            existing = next((u for u in self.users if u['username'].lower() == username.lower()), None)
            if existing:
                existing['passwordHash'] = pw_hash
                existing['role'] = 'admin'
                existing['disabled'] = False
                self._save_users_locked()
                return self._public_user(existing)
            user = self._create_user_locked(username, password, 'admin', 'Администратор', '')
            return self._public_user(user)

    def _create_user_locked(self, username, password, role, display_name='', email=''):
        username = (username or '').strip()
        if not USERNAME_RE.fullmatch(username):
            raise AuthError('Логин: 2–32 символа (латиница, цифры, ., _, -)')
        if role not in ROLES:
            raise AuthError(f'Неизвестная роль. Доступны: {", ".join(ROLES)}')
        email = (email or '').strip()
        if email and not EMAIL_RE.fullmatch(email):
            raise AuthError('Некорректный формат email')
        if any(u['username'].lower() == username.lower() for u in self.users):
            raise AuthError(f'Пользователь «{username}» уже существует', 409)
        user = {
            'id': secrets.token_hex(6),
            'username': username,
            'displayName': (display_name or username).strip()[:64],
            'email': email[:128],
            'role': role,
            'passwordHash': hash_password(password),
            'disabled': False,
            'created': _now_iso(),
            'lastLogin': None,
            'apiTokenHash': None,
        }
        self.users.append(user)
        self._save_users_locked()
        return user

    def _create_session_locked(self, user):
        self._prune_sessions_locked()
        sid = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(24)
        sess = {'userId': user['id'], 'csrf': csrf, 'exp': time.time() + SESSION_TTL}
        self.sessions[sid] = sess
        self._save_sessions_locked()
        return sid, sess

    def login(self, username, password, ip=''):
        if not self.limiter.check_allowed(ip):
            if self.notifier:
                self.notifier.emit(
                    'login_failed',
                    'Превышен лимит попыток входа',
                    f'IP {ip} временно заблокирован после серии неудачных входов (логин: {username}).',
                    dedup_key=f'ratelimit:{ip}',
                    cooldown_sec=120,
                )
            raise AuthError('Слишком много попыток входа. Подождите 2 минуты.', 429)
        with self.lock:
            user = next((u for u in self.users if u['username'].lower() == (username or '').strip().lower()), None)
            valid = bool(user and not user.get('disabled') and verify_password(password, user.get('passwordHash')))
            if not valid:
                hits = self.limiter.record_failure(ip)
                self.record_audit(username or 'unknown', 'login_failed', f'attempt #{hits}', ip=ip, ok=False)
                if self.notifier and hits >= 3:
                    self.notifier.emit(
                        'login_failed',
                        'Неудачные попытки входа в NetForge Studio',
                        f'Логин: {username or "?"}\nIP: {ip}\nПопытка #{hits}',
                        dedup_key=f'loginfail:{ip}',
                        cooldown_sec=60,
                    )
                raise AuthError('Неверный логин или пароль', 401)
            self.limiter.clear(ip)
            user['lastLogin'] = _now_iso()
            self._save_users_locked()
            sid, sess = self._create_session_locked(user)
        self.record_audit(user['username'], 'login', user['role'], ip=ip)
        return self._public_user(user), sid, sess['csrf']

    def logout(self, sid, ip=''):
        actor = ''
        with self.lock:
            sess = self.sessions.pop(sid, None)
            if sess:
                self._save_sessions_locked()
                u = next((u for u in self.users if u['id'] == sess['userId']), None)
                actor = u['username'] if u else ''
        if actor:
            self.record_audit(actor, 'logout', '', ip=ip)

    def authenticate_request(self, headers):
        """Return (public_user, csrf_token, auth_type) or (None, None, None)."""
        auth_hdr = (headers.get('Authorization') or '').strip()
        if auth_hdr.lower().startswith('bearer '):
            raw_tok = auth_hdr[7:].strip()
            if raw_tok:
                tok_hash = hashlib.sha256(raw_tok.encode('utf-8')).hexdigest()
                with self.lock:
                    for u in self.users:
                        if not u.get('disabled') and u.get('apiTokenHash') and hmac.compare_digest(u['apiTokenHash'], tok_hash):
                            return self._public_user(u), None, 'bearer'
        raw_cookie = headers.get('Cookie')
        if raw_cookie:
            jar = http.cookies.SimpleCookie()
            try:
                jar.load(raw_cookie)
            except http.cookies.CookieError:
                return None, None, None
            morsel = jar.get('nf_session')
            if morsel and morsel.value:
                with self.lock:
                    sess = self.sessions.get(morsel.value)
                    if sess and sess.get('exp', 0) > time.time():
                        u = next((u for u in self.users if u['id'] == sess['userId'] and not u.get('disabled')), None)
                        if u:
                            return self._public_user(u), sess['csrf'], 'cookie'
        return None, None, None

    @staticmethod
    def has_min_role(user, min_role):
        if not user:
            return False
        return ROLE_RANK.get(user.get('role'), 0) >= ROLE_RANK.get(min_role, 99)

    def list_users(self):
        with self.lock:
            return [self._public_user(u) for u in self.users]

    def create_user(self, data, actor='', ip=''):
        with self.lock:
            user = self._create_user_locked(
                data.get('username'),
                data.get('password'),
                data.get('role', 'viewer'),
                data.get('displayName', ''),
                data.get('email', ''),
            )
            pub = self._public_user(user)
        self.record_audit(actor, 'user_create', f"{pub['username']} ({pub['role']})", ip=ip)
        if self.notifier:
            self.notifier.emit('user_changed', 'Создан пользователь', f"Пользователь {pub['username']} (роль: {pub['roleLabel']}) создан администратором {actor}.")
        return pub

    def update_user(self, uid, data, actor_user, ip=''):
        with self.lock:
            target = next((u for u in self.users if u['id'] == uid), None)
            if not target:
                raise AuthError('Пользователь не найден', 404)
            active_admins = [u for u in self.users if u['role'] == 'admin' and not u.get('disabled')]
            target = dict(target)
            sessions = self.sessions
            if 'role' in data:
                new_role = data['role']
                if new_role not in ROLES:
                    raise AuthError('Неизвестная роль')
                if target['role'] == 'admin' and new_role != 'admin' and len(active_admins) <= 1:
                    raise AuthError('Нельзя понизить последнего активного администратора', 409)
                target['role'] = new_role
            if 'disabled' in data:
                dis = bool(data['disabled'])
                if dis and target['role'] == 'admin' and len(active_admins) <= 1:
                    raise AuthError('Нельзя заблокировать последнего активного администратора', 409)
                target['disabled'] = dis
                if dis:
                    sessions = {key: value for key, value in self.sessions.items() if value['userId'] != uid}
            if 'displayName' in data:
                target['displayName'] = str(data['displayName'] or target['username']).strip()[:64]
            if 'email' in data:
                em = str(data['email'] or '').strip()
                if em and not EMAIL_RE.fullmatch(em):
                    raise AuthError('Некорректный формат email')
                target['email'] = em[:128]
            if data.get('password'):
                target['passwordHash'] = hash_password(data['password'])
            users = [target if u['id'] == uid else u for u in self.users]
            with self.store.transaction() as db:
                self.store.write(db, 'auth_users', users)
                if sessions is not self.sessions:
                    self.store.write(db, 'auth_sessions', sessions)
            self.users, self.sessions = users, sessions
            pub = self._public_user(target)
        self.record_audit(actor_user['username'], 'user_update', f"{pub['username']} ({pub['role']})", ip=ip)
        if self.notifier:
            self.notifier.emit('user_changed', 'Изменён пользователь', f"Администратор {actor_user['username']} обновил профиль {pub['username']} (роль: {pub['roleLabel']}).")
        return pub

    def delete_user(self, uid, actor_user, ip=''):
        with self.lock:
            target = next((u for u in self.users if u['id'] == uid), None)
            if not target:
                raise AuthError('Пользователь не найден', 404)
            if target['id'] == actor_user['id']:
                raise AuthError('Нельзя удалить собственную учётную запись', 409)
            active_admins = [u for u in self.users if u['role'] == 'admin' and not u.get('disabled')]
            if target['role'] == 'admin' and not target.get('disabled') and len(active_admins) <= 1:
                raise AuthError('Нельзя удалить последнего администратора', 409)
            self.users = [u for u in self.users if u['id'] != uid]
            for sid in [k for k, s in self.sessions.items() if s['userId'] == uid]:
                self.sessions.pop(sid, None)
            self._save_users_locked()
            self._save_sessions_locked()
            uname = target['username']
        self.record_audit(actor_user['username'], 'user_delete', uname, ip=ip)
        if self.notifier:
            self.notifier.emit('user_changed', 'Удалён пользователь', f"Пользователь {uname} удалён администратором {actor_user['username']}.")

    def change_own_password(self, user_id, old_password, new_password, ip=''):
        with self.lock:
            target = next((u for u in self.users if u['id'] == user_id), None)
            if not target or not verify_password(old_password, target.get('passwordHash')):
                raise AuthError('Неверный текущий пароль', 401)
            target['passwordHash'] = hash_password(new_password)
            self._save_users_locked()
            uname = target['username']
        self.record_audit(uname, 'password_change', uname, ip=ip)

    def rotate_api_token(self, user_id, ip=''):
        raw = 'nf_' + secrets.token_urlsafe(32)
        tok_hash = hashlib.sha256(raw.encode('utf-8')).hexdigest()
        with self.lock:
            target = next((u for u in self.users if u['id'] == user_id), None)
            if not target:
                raise AuthError('Пользователь не найден', 404)
            target['apiTokenHash'] = tok_hash
            self._save_users_locked()
            uname = target['username']
        self.record_audit(uname, 'api_token_rotate', uname, ip=ip)
        return {'token': raw, 'username': uname}
