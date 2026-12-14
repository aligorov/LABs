"""Authenticated HTTP client shared by the two local showcase builders."""
import argparse
from getpass import getpass
from http.cookiejar import CookieJar
import json
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPCookieProcessor, Request, build_opener


class Client:
    def __init__(self, base):
        self.base = base.rstrip('/')
        url = urlsplit(self.base)
        if url.scheme not in ('http', 'https') or not url.hostname or url.username or url.query or url.fragment:
            raise ValueError('Укажите адрес панели без логина, пароля и параметров')
        self.opener = build_opener(HTTPCookieProcessor(CookieJar()))
        self.csrf = None

    def __call__(self, path, method='GET', body=None, timeout=60):
        data = json.dumps(body).encode() if body is not None else None
        headers = {'Content-Type': 'application/json', 'X-Workspace': 'shared'}
        if self.csrf and method != 'GET':
            headers['X-CSRF-Token'] = self.csrf
        request = Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with self.opener.open(request, timeout=timeout) as response:
                return json.load(response)
        except HTTPError as exc:
            with exc:
                try:
                    message = json.load(exc).get('error')
                except (ValueError, AttributeError):
                    message = exc.reason
            raise RuntimeError(f'{method} {path} — HTTP {exc.code}, {message}') from None

    def login(self, username, setup):
        initial = self('/api/health').get('setupRequired')
        if initial and not setup:
            raise RuntimeError('Сначала создайте администратора в панели или укажите --setup-admin')
        if setup and not initial:
            raise RuntimeError('Администратор уже создан. Войдите без --setup-admin')
        password = getpass('Новый пароль администратора: ' if initial else 'Пароль: ')
        path = '/api/auth/setup' if initial else '/api/auth/login'
        result = self(path, 'POST', {'username': username, 'password': password})
        self.csrf = result['csrfToken']


def wait_ready(api, expected, timeout):
    deadline = time.monotonic() + timeout
    pending = list(expected)
    while pending:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError('Истекло время запуска. Не готовы — ' + ', '.join(pending))
        nodes = {n['id']: n for n in api('/api/lab', timeout=min(remaining, 20))['nodes']}
        pending = []
        for name, slot in expected.items():
            node = nodes.get(slot)
            if not node or node['name'] != name:
                raise RuntimeError(f'Схема изменилась во время запуска устройства {name}')
            if node.get('status') == 'error' or node.get('scriptError'):
                reason = node.get('error') or node.get('scriptError') or 'Ошибка запуска'
                raise RuntimeError(f'{name} — {reason}')
            if node.get('status') != 'running':
                pending.append(name)
        if pending:
            print('Ожидают запуска —', ', '.join(pending))
            time.sleep(min(5, max(0, deadline - time.monotonic())))


def build(api, nodes, links, networks, *, start, timeout, after_start=None):
    lab = api('/api/lab')
    if any(lab.get(key) for key in ('nodes', 'links', 'groups', 'notes')):
        raise RuntimeError('Общий стенд не пуст. Для примера используйте отдельный пустой стенд.')
    ids = {}
    for name, kind, model, ports, x, y, comment, script, *ram in nodes:
        body = dict(name=name, kind=kind, ports=ports, x=x, y=y, comment=comment)
        if model:
            body['model'] = model
        if script:
            body['script'] = script
        if ram and kind == 'router':
            body['ram'] = ram[0]
        snap = api('/api/nodes', 'POST', body)
        ids[name] = next(n['id'] for n in snap['nodes'] if n['name'] == name)
        if name in networks:
            api(f'/api/nodes/{ids[name]}/settings', 'PATCH', {'network': networks[name]})
        print(f'+ {name:9} slot {ids[name]:>3}  {model or kind}')
    for a, pa, b, pb in links:
        api('/api/links', 'POST', {'a': [ids[a], pa], 'b': [ids[b], pb]})
    print(f'Создано кабелей — {len(links)}')
    if not start:
        print('Схема сохранена без запуска CHR и ПК.')
        return
    for name, kind, *_ in nodes:
        if kind in ('router', 'pc'):
            api(f'/api/nodes/{ids[name]}/start', 'POST', {})
    wait_ready(api, ids, timeout)
    if after_start:
        after_start(api, ids)
    print('Готово. Откройте', api.base)


def run(nodes, links, networks=None, timeout=600, after_start=None):
    parser = argparse.ArgumentParser(description='Создать демонстрационную схему на пустом общем стенде.')
    parser.add_argument('url', nargs='?', default='http://127.0.0.1:8088')
    parser.add_argument('--username', default='admin')
    parser.add_argument('--setup-admin', action='store_true', help='Создать первого администратора на чистой установке')
    parser.add_argument('--no-start', action='store_true', help='Сохранить схему без запуска CHR и ПК')
    parser.add_argument('--timeout', type=int, default=timeout, help='Время ожидания запуска в секундах')
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error('Время ожидания должно быть больше нуля')
    try:
        api = Client(args.url)
        api.login(args.username, args.setup_admin)
        try:
            build(api, nodes, links, networks or {}, start=not args.no_start, timeout=args.timeout, after_start=after_start)
        finally:
            api('/api/auth/logout', 'POST', {})
    except (OSError, RuntimeError, ValueError) as exc:
        parser.exit(1, f'{exc}\n')
