"""Single-use previews for the built-in assistant's shared graph edits."""
from collections import OrderedDict
import hashlib
import json
import secrets
import threading
import time

from auth_notify import AuthError
from mcp_server import LOCAL_TOOLS, McpError, tool_allowed

EDIT_TOOLS = frozenset({
    'lab_manage_node', 'lab_manage_link', 'lab_manage_groups_notes', 'lab_set_ui_mode',
    'lab_racks', 'lab_link_state', 'lab_node_power',
})
READ_TOOLS = frozenset({
    'lab_topology', 'lab_design_audit', 'lab_design_bom', 'lab_generate_vendor_cli',
    'mikrotik_list_routers', 'real_network_topology',
})
RECEIPTS = 'ai_confirmed_changes'


def revision(lab):
    with lab.lock:
        payload = [lab.store.get('restore_id'), lab.graph]
        return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def preview(lab, tool, args):
    """Describe the target and previous values locally, without sending them to the provider."""
    action = args.get('action', '')
    schema = LOCAL_TOOLS[tool]['inputSchema']
    if tool == 'lab_manage_node' and action == 'get_script':
        raise AuthError('Откройте скрипт запуска в редакторе устройства. Чат его не читает.', 403)
    if any(arg not in args for arg in schema.get('required', ())):
        raise AuthError('Не указаны обязательные поля изменения')
    for key, spec in schema['properties'].items():
        if 'enum' in spec and args.get(key) not in spec['enum']:
            raise AuthError(f'Некорректное значение поля {key}')
    fields = args.get('data', {})
    before = {}
    target = ''
    if not isinstance(fields, dict):
        raise AuthError('Некорректные поля изменения')
    if tool in ('lab_manage_node', 'lab_node_power') and action != 'add':
        slot = lab.mcp._resolve_node(args.get('node'))['id']
        node = lab.lookup(slot)
        target = f'{node["name"]} (#{slot})'
        if tool == 'lab_node_power':
            before = {'status': lab.status(slot)}
        elif action == 'delete':
            before = {'name': node['name'], 'kind': node.get('kind', 'router'),
                      'links': sum(slot in (link['a'][0], link['b'][0]) for link in lab.graph['links'])}
        else:
            before = {key: node.get(key) for key in fields}
        if action == 'set_script' and not isinstance(fields.get('script'), str):
            raise AuthError('Укажите скрипт запуска для изменения')
    elif tool in ('lab_manage_link', 'lab_link_state') and action != 'add':
        lid = args.get('link_id')
        before = next((link for link in lab.graph['links'] if link['id'] == lid), {})
        if not before:
            raise AuthError('Кабель не найден', 404)
        target = str(lid)
    elif tool == 'lab_racks':
        rid = args.get('rackId')
        before = next((g for g in lab.graph['groups'] if g['id'] == rid), {})
        target = before.get('name', args.get('name', ''))
        if args.get('nodeId') is not None:
            node = lab.lookup(args['nodeId'])
            target = f'{target} · {node["name"]}'
            before = {k: node.get(k) for k in ('rackId', 'rackUnit', 'rackHeight')}
    elif tool == 'lab_manage_groups_notes':
        key = 'notes' if 'note' in action else 'groups'
        before = next((v for v in lab.graph.get(key, []) if v['id'] == args.get('id')), {})
        target = before.get('name', fields.get('name', ''))
    elif tool == 'lab_set_ui_mode':
        before = {'uiMode': lab.graph.get('uiMode', 'lab')}
    return {'tool': tool, 'scope': 'shared', 'target': target or fields.get('name', ''),
            'before': before, 'requested': args}


class PendingChanges:
    def __init__(self, lab):
        self.lab = lab
        self.lock = threading.Lock()
        self.pending = OrderedDict()

    def propose(self, user_id, request_id, expected_revision, name, args):
        if not user_id or name not in EDIT_TOOLS:
            raise AuthError('Изменение недоступно', 403)
        if not isinstance(request_id, str) or not 1 <= len(request_id) <= 100:
            raise AuthError('Некорректный идентификатор запроса')
        key = hashlib.sha256(json.dumps([user_id, request_id]).encode()).hexdigest()
        with self.lock, self.lab.lock:
            if key in self.lab.store.get(RECEIPTS, {}):
                raise AuthError('Этот запрос уже обработан. Обновите схему.', 409)
            if revision(self.lab) != expected_revision:
                raise AuthError('Схема изменилась во время ответа. Повторите запрос.', 409)
            try:
                info = preview(self.lab, name, args)
            except McpError as exc:
                raise AuthError(exc.message) from exc
            for token, item in self.pending.items():
                if item['key'] == key and item['expires'] > time.monotonic():
                    if item['info'] != info or item['revision'] != expected_revision:
                        raise AuthError('Идентификатор уже относится к другому запросу', 409)
                    return {**info, 'id': token}
            token = secrets.token_hex(16)
            self.pending[token] = dict(key=key, owner=user_id, info=info, revision=expected_revision,
                                       expires=time.monotonic() + 300)
            while len(self.pending) > 128:
                self.pending.popitem(last=False)
            return {**info, 'id': token}

    def confirm(self, token, user, scope):
        if scope != 'shared' or not isinstance(token, str):
            raise AuthError('Укажите изменение для общего стенда', 403)
        with self.lock, self.lab.lock:
            receipts = self.lab.store.get(RECEIPTS, {})
            for previous in receipts.values():
                if previous['id'] == token and previous['owner'] == user['id']:
                    if previous['status'] == 'applied':
                        return {'ok': True, 'duplicate': True, 'tool': previous['tool']}
                    raise AuthError('Запрос уже выполнялся. Проверьте текущее состояние стенда.', 409)
            change = self.pending.get(token)
            if not change or change['expires'] < time.monotonic():
                raise AuthError('Предложение истекло. Запросите новое изменение.', 409)
            info = change['info']
            if change['owner'] != user['id'] or not tool_allowed(info['tool'], user['role']):
                raise AuthError('Операция недоступна для текущего пользователя', 403)
            if change['revision'] != revision(self.lab):
                raise AuthError('Схема изменилась. Проверьте цель и повторите запрос.', 409)
            if info['tool'] == 'lab_node_power' and preview(self.lab, info['tool'], info['requested']) != info:
                del self.pending[token]
                raise AuthError('Состояние устройства изменилось. Повторите запрос.', 409)
            # Reserve before the side effect. A restart during execution must
            # never translate a retry into a second change.
            receipt = dict(id=token, owner=user['id'], tool=info['tool'], status='pending')
            receipts[change['key']] = receipt
            while len(receipts) > 256:
                receipts.pop(next(iter(receipts)))
            self.lab.store.set(RECEIPTS, receipts)
            del self.pending[token]
            try:
                result = self.lab.mcp._call_tool(info['tool'], info['requested'], user_role=user['role'], use_gateway=False)
                if result.get('isError'):
                    raise AuthError(result['content'][0]['text'])
            except (McpError, AuthError) as exc:
                receipt['status'] = 'failed'
                self.lab.store.set(RECEIPTS, receipts)
                raise AuthError(str(exc)) from exc
            receipt['status'] = 'applied'
            self.lab.store.set(RECEIPTS, receipts)
            return {'ok': True, 'duplicate': False, 'tool': info['tool']}
