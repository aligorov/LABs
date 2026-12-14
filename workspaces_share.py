"""Per-user personal graph workspaces and shareable view/review links with comments."""

from datetime import datetime, timezone
import json
import secrets
import threading
import time

from auth_notify import AuthError
from design_catalog import DESIGN_MODELS
from design_engine import (
    build_design_bom,
    generate_node_cli,
    run_design_audit,
    validate_design_link_fields,
    validate_design_node_fields,
)
from models_catalog import MIKROTIK_MODELS, VENDOR_MODELS
from racks import detach_rack_nodes, is_rack, mutate_racks, preserve_rack_position, rack_inventory

EMPTY_GRAPH = lambda: {'nodes': [], 'links': [], 'groups': [], 'notes': [], 'uiMode': 'design', 'next_id': 1}


def _now_iso():
    return datetime.now(timezone.utc).isoformat()


class WorkspaceShareManager:
    """Manages isolated per-user topology graphs and public/review share links with comments."""

    def __init__(self, store, notifier=None):
        self.store = store
        self.notifier = notifier
        self.lock = threading.RLock()
        self.user_graphs = self.store.seed('user_graphs', lambda: {})
        self.shares = self.store.seed('share_links', lambda: {})

    def _save_graphs_locked(self):
        self.store.set('user_graphs', self.user_graphs)

    def _save_shares_locked(self):
        self.store.set('share_links', self.shares)

    # ---------- Per-user personal graph ----------
    def get_user_graph(self, user_id):
        with self.lock:
            g = self.user_graphs.get(user_id)
            if not g:
                g = EMPTY_GRAPH()
                self.user_graphs[user_id] = g
                self._save_graphs_locked()
            return json.loads(json.dumps(g))

    def save_user_graph(self, user_id, graph):
        with self.lock:
            self.user_graphs[user_id] = json.loads(json.dumps(graph))
            self._save_graphs_locked()
            return self.get_user_graph(user_id)

    def rack_view(self, user_id, request=None):
        with self.lock:
            graph = self.get_user_graph(user_id)
            if request is None:
                return rack_inventory(graph)
            graph, selected = mutate_racks(graph, request)
            inventory = rack_inventory(graph)
            graphs = {**self.user_graphs, user_id: graph}
            self.store.set('user_graphs', graphs)
            self.user_graphs = graphs
            return {**inventory, 'selectedRackId': selected, 'snapshot': self.snapshot_user_graph(user_id)}

    def clone_from_shared(self, user_id, shared_graph):
        with self.lock:
            cloned = json.loads(json.dumps(shared_graph))
            for node in cloned.get('nodes', []):
                node.pop('script', None)
            cloned['uiMode'] = 'design'
            self.user_graphs[user_id] = cloned
            self._save_graphs_locked()
            return self.get_user_graph(user_id)

    def snapshot_user_graph(self, user_id):
        g = self.get_user_graph(user_id)
        nodes = []
        for n in g.get('nodes', []):
            item = {**n, 'status': 'stopped'}
            mid = item.get('model')
            m = MIKROTIK_MODELS.get(mid) or VENDOR_MODELS.get(mid) or DESIGN_MODELS.get(mid)
            if m:
                item['modelInfo'] = {
                    'label': m['label'],
                    'note': m.get('note', ''),
                    'specs': m.get('specs'),
                    'category': m.get('category', ''),
                    'vendor': m.get('vendor', 'mikrotik'),
                    'hardware': m.get('hardware'),
                }
            nodes.append(item)
        return {
            'nodes': nodes,
            'links': g.get('links', []),
            'groups': g.get('groups', []),
            'notes': g.get('notes', []),
            'uiMode': g.get('uiMode', 'design'),
            'scope': 'personal',
            'captures': {},
            'linkStats': {},
        }

    # ---------- Lightweight personal graph mutations ----------
    def personal_add_node(self, user_id, data):
        with self.lock:
            g = self.get_user_graph(user_id)
            kind = data.get('kind', 'device')
            model_id = data.get('model')
            prof = MIKROTIK_MODELS.get(model_id) or VENDOR_MODELS.get(model_id) or DESIGN_MODELS.get(model_id)
            ports_cnt = int(data.get('ports') or (prof['ports'] if prof else 4))
            ports_cnt = max(1, min(54, ports_cnt))
            slot = int(g.get('next_id', 1))
            while any(n['id'] == slot for n in g['nodes']):
                slot += 1
            name = str(data.get('name') or f'DEV{slot}').strip()[:32]
            if not name:
                raise AuthError('Укажите имя устройства')
            node = {
                'id': slot,
                'name': name,
                'kind': kind,
                'ports': list(range(1, ports_cnt + 1)),
                'x': max(0, min(16384, int(data.get('x', 200)))),
                'y': max(0, min(16384, int(data.get('y', 200)))),
            }
            if model_id and prof:
                node['model'] = model_id
                if prof.get('portNames') and ports_cnt == prof['ports']:
                    node['portNames'] = dict(prof['portNames'])
            if data.get('comment'):
                node['comment'] = str(data['comment']).strip()[:500]
            if data.get('groupId'):
                node['groupId'] = str(data['groupId'])
            try:
                df = validate_design_node_fields(data, node['ports'])
            except ValueError as exc:
                raise AuthError(str(exc)) from exc
            for k, v in df.items():
                if v is not None:
                    node[k] = v
            g['nodes'].append(node)
            g['next_id'] = slot + 1
            self.save_user_graph(user_id, g)
            return self.snapshot_user_graph(user_id)

    def personal_edit_node(self, user_id, slot, data):
        with self.lock:
            g = self.get_user_graph(user_id)
            node = next((n for n in g['nodes'] if n['id'] == slot), None)
            if not node:
                raise AuthError('Узел не найден', 404)
            if 'name' in data and str(data['name']).strip():
                node['name'] = str(data['name']).strip()[:32]
            if 'comment' in data:
                node['comment'] = str(data['comment'] or '').strip()[:500]
            if 'x' in data and 'y' in data:
                node['x'] = max(0, min(16384, int(data['x'])))
                node['y'] = max(0, min(16384, int(data['y'])))
            if 'groupId' in data:
                node.update(preserve_rack_position(node, g['groups']))
                if data['groupId']:
                    node['groupId'] = str(data['groupId'])
                else:
                    node.pop('groupId', None)
            try:
                df = validate_design_node_fields(data, node['ports'])
            except ValueError as exc:
                raise AuthError(str(exc)) from exc
            for k, v in df.items():
                if v is None:
                    node.pop(k, None)
                else:
                    node[k] = v
            self.save_user_graph(user_id, g)
            return self.snapshot_user_graph(user_id)

    def personal_move_nodes(self, user_id, positions):
        with self.lock:
            g = self.get_user_graph(user_id)
            by_id = {n['id']: n for n in g['nodes']}
            for item in (positions or []):
                nid = item.get('id')
                if nid in by_id:
                    by_id[nid]['x'] = max(0, min(16384, int(item.get('x', 0))))
                    by_id[nid]['y'] = max(0, min(16384, int(item.get('y', 0))))
            self.save_user_graph(user_id, g)
            return self.snapshot_user_graph(user_id)

    def personal_delete_nodes(self, user_id, ids):
        id_set = set(ids or [])
        with self.lock:
            g = self.get_user_graph(user_id)
            g['nodes'] = [n for n in g['nodes'] if n['id'] not in id_set]
            g['links'] = [l for l in g['links'] if l['a'][0] not in id_set and l['b'][0] not in id_set]
            self.save_user_graph(user_id, g)
            return self.snapshot_user_graph(user_id)

    def personal_add_link(self, user_id, data):
        with self.lock:
            g = self.get_user_graph(user_id)
            a, b = data.get('a'), data.get('b')
            if not (isinstance(a, list) and isinstance(b, list) and len(a) == 2 and len(b) == 2):
                raise AuthError('Укажите два порта для соединения')
            if a[0] == b[0]:
                raise AuthError('Нельзя соединить порты одного устройства')
            for l in g['links']:
                if l['a'] in (a, b) or l['b'] in (a, b):
                    raise AuthError('Один из портов уже занят', 409)
            g['links'].append({'id': secrets.token_hex(6), 'a': a, 'b': b})
            self.save_user_graph(user_id, g)
            return self.snapshot_user_graph(user_id)

    def personal_edit_link(self, user_id, link_id, data):
        with self.lock:
            g = self.get_user_graph(user_id)
            link = next((l for l in g['links'] if l['id'] == link_id), None)
            if not link:
                raise AuthError('Кабель не найден', 404)
            try:
                upd = validate_design_link_fields(data)
            except ValueError as exc:
                raise AuthError(str(exc)) from exc
            for k, v in upd.items():
                if v is None or v == 'auto':
                    link.pop(k, None)
                else:
                    link[k] = v
            self.save_user_graph(user_id, g)
            return self.snapshot_user_graph(user_id)

    def personal_delete_link(self, user_id, link_id):
        with self.lock:
            g = self.get_user_graph(user_id)
            g['links'] = [l for l in g['links'] if l['id'] != link_id]
            self.save_user_graph(user_id, g)
            return self.snapshot_user_graph(user_id)

    def personal_add_note(self, user_id, data):
        with self.lock:
            g = self.get_user_graph(user_id)
            text = str(data.get('text') or '').strip()[:400]
            if not text:
                raise AuthError('Введите текст заметки')
            note = {
                'id': 'n-' + secrets.token_hex(4),
                'text': text,
                'color': data.get('color') if data.get('color') in ('yellow', 'blue', 'green', 'pink') else 'yellow',
                'x': max(0, min(16384, int(data.get('x', 120)))),
                'y': max(0, min(16384, int(data.get('y', 120)))),
            }
            g.setdefault('notes', []).append(note)
            self.save_user_graph(user_id, g)
            return note, self.snapshot_user_graph(user_id)

    def personal_edit_note(self, user_id, nid, data):
        with self.lock:
            g = self.get_user_graph(user_id)
            note = next((n for n in g.get('notes', []) if n['id'] == nid), None)
            if not note:
                raise AuthError('Заметка не найдена', 404)
            if 'text' in data and str(data['text']).strip():
                note['text'] = str(data['text']).strip()[:400]
            if data.get('color') in ('yellow', 'blue', 'green', 'pink'):
                note['color'] = data['color']
            if 'x' in data and 'y' in data:
                note['x'] = max(0, min(16384, int(data['x'])))
                note['y'] = max(0, min(16384, int(data['y'])))
            self.save_user_graph(user_id, g)
            return self.snapshot_user_graph(user_id)

    def personal_delete_note(self, user_id, nid):
        with self.lock:
            g = self.get_user_graph(user_id)
            g['notes'] = [n for n in g.get('notes', []) if n['id'] != nid]
            self.save_user_graph(user_id, g)
            return self.snapshot_user_graph(user_id)

    def personal_add_group(self, user_id, data):
        with self.lock:
            g = self.get_user_graph(user_id)
            name = str(data.get('name') or '').strip()[:48]
            if not name:
                raise AuthError('Укажите название подкарты / шкафа')
            grp = {
                'id': 'g-' + secrets.token_hex(4),
                'name': name,
                'comment': str(data.get('comment') or '').strip()[:500],
                'x': max(0, min(16384, int(data.get('x', 200)))),
                'y': max(0, min(16384, int(data.get('y', 200)))),
                'kind': 'submap',
            }
            g.setdefault('groups', []).append(grp)
            for nid in (data.get('nodeIds') or []):
                for n in g['nodes']:
                    if n['id'] == nid:
                        n.update(preserve_rack_position(n, g['groups']))
                        n['groupId'] = grp['id']
            self.save_user_graph(user_id, g)
            return grp, self.snapshot_user_graph(user_id)

    def personal_edit_group(self, user_id, gid, data):
        with self.lock:
            graph = self.get_user_graph(user_id)
            group = next((item for item in graph['groups'] if item['id'] == gid), None)
            if group is None:
                raise AuthError('Подкарта не найдена', 404)
            if 'name' in data:
                name = data['name'].strip() if isinstance(data['name'], str) else ''
                if not name or len(name) > 48:
                    raise AuthError('Укажите название подкарты (до 48 символов)')
                if is_rack(group):
                    group['kind'] = 'rack'
                group['name'] = name
            if 'comment' in data:
                group['comment'] = str(data['comment'] or '').strip()[:500]
            if 'x' in data and 'y' in data:
                if any(type(data[key]) is not int or not 0 <= data[key] <= 16384 for key in ('x', 'y')):
                    raise AuthError('Некорректные координаты подкарты')
                group.update(x=data['x'], y=data['y'])
            if 'expanded' in data:
                group['expanded'] = bool(data['expanded'])
            add = data.get('addNodes')
            remove = data.get('removeNodes')
            for node in graph['nodes']:
                if isinstance(add, list) and node['id'] in add:
                    node.update(preserve_rack_position(node, graph['groups']))
                    node['groupId'] = gid
                if isinstance(remove, list) and node.get('groupId') == gid and node['id'] in remove:
                    node.update(preserve_rack_position(node, graph['groups']))
                    node.pop('groupId')
            self.save_user_graph(user_id, graph)
            return self.snapshot_user_graph(user_id)

    def personal_delete_group(self, user_id, gid):
        with self.lock:
            graph = self.get_user_graph(user_id)
            group = next((item for item in graph['groups'] if item['id'] == gid), None)
            if group is None:
                raise AuthError('Подкарта не найдена', 404)
            parent = group.get('parentGroupId')
            graph['nodes'] = detach_rack_nodes(graph, gid)
            graph['groups'].remove(group)
            for item, field in [(node, 'groupId') for node in graph['nodes']] + [
                (child, 'parentGroupId') for child in graph['groups']
            ]:
                if item.get(field) == gid:
                    if parent:
                        item[field] = parent
                    else:
                        item.pop(field)
            self.save_user_graph(user_id, graph)
            return self.snapshot_user_graph(user_id)

    # ---------- Share links & Review comments ----------
    def create_share(self, user, data):
        scope = data.get('scope', 'shared')
        if scope not in ('shared', 'personal', 'real'):
            raise AuthError('scope должен быть shared, personal или real')
        permission = data.get('permission', 'comment')
        if permission not in ('view', 'comment'):
            raise AuthError('Права ссылки: view или comment')
        title = str(data.get('title') or 'Схема сети для просмотра').strip()[:80]
        ttl_hours = data.get('expiresHours')
        exp_ts = None
        if ttl_hours not in (None, '', 0, '0'):
            try:
                hrs = int(ttl_hours)
            except (TypeError, ValueError) as exc:
                raise AuthError('Срок действия в часах должен быть числом') from exc
            if hrs > 0:
                exp_ts = time.time() + min(hrs, 24 * 365) * 3600
        token = secrets.token_urlsafe(18)
        entry = {
            'token': token,
            'title': title,
            'scope': scope,
            'ownerId': user['id'],
            'ownerName': user['username'],
            'permission': permission,
            'created': _now_iso(),
            'expiresAt': exp_ts,
            'comments': [],
        }
        with self.lock:
            self.shares[token] = entry
            self._save_shares_locked()
        return self._public_share(entry)

    @staticmethod
    def _public_share(entry):
        return {
            'token': entry['token'],
            'title': entry['title'],
            'scope': entry['scope'],
            'ownerId': entry['ownerId'],
            'ownerName': entry['ownerName'],
            'permission': entry['permission'],
            'created': entry['created'],
            'expiresAt': entry.get('expiresAt'),
            'expired': bool(entry.get('expiresAt') and time.time() > entry['expiresAt']),
            'commentsCount': len(entry.get('comments') or []),
            'openComments': sum(1 for c in (entry.get('comments') or []) if not c.get('resolved')),
        }

    def list_shares(self, user):
        with self.lock:
            items = list(self.shares.values())
            if user['role'] != 'admin':
                items = [s for s in items if s['ownerId'] == user['id']]
            return [self._public_share(s) for s in reversed(items)]

    def delete_share(self, token, user):
        with self.lock:
            entry = self.shares.get(token)
            if not entry:
                raise AuthError('Ссылка не найдена', 404)
            if user['role'] != 'admin' and entry['ownerId'] != user['id']:
                raise AuthError('Нет прав на удаление чужой ссылки', 403)
            self.shares.pop(token, None)
            self._save_shares_locked()

    def get_shared_view(self, token, shared_graph, real_mgr=None):
        with self.lock:
            entry = self.shares.get(token)
            if not entry:
                raise AuthError('Ссылка не найдена или отозвана', 404)
            if entry.get('expiresAt') and time.time() > entry['expiresAt']:
                raise AuthError('Срок действия ссылки истёк', 410)
            if entry['scope'] == 'personal':
                snap = self.snapshot_user_graph(entry['ownerId'])
                raw_graph = self.get_user_graph(entry['ownerId'])
            elif entry['scope'] == 'real' and real_mgr is not None:
                snap = real_mgr.snapshot(strip_access=True)
                raw_graph = real_mgr.get_graph()
            else:
                raw_graph = json.loads(json.dumps(shared_graph))
                nodes = []
                for n in raw_graph.get('nodes', []):
                    # Strip sensitive startup scripts from guest view
                    safe = {k: v for k, v in n.items() if k not in ('script',)}
                    safe['status'] = 'running'
                    mid = safe.get('model')
                    m = MIKROTIK_MODELS.get(mid) or VENDOR_MODELS.get(mid) or DESIGN_MODELS.get(mid)
                    if m:
                        safe['modelInfo'] = {
                            'label': m['label'], 'note': m.get('note', ''), 'specs': m.get('specs'),
                            'category': m.get('category', ''), 'vendor': m.get('vendor', 'mikrotik'),
                            'hardware': m.get('hardware'),
                        }
                    nodes.append(safe)
                snap = {
                    'nodes': nodes,
                    'links': raw_graph.get('links', []),
                    'groups': raw_graph.get('groups', []),
                    'notes': raw_graph.get('notes', []),
                    'uiMode': 'design',
                    'scope': 'shared',
                    'captures': {},
                    'linkStats': {},
                }
            return {
                'share': self._public_share(entry),
                'lab': snap,
                'comments': list(entry.get('comments') or []),
                'bom': build_design_bom(raw_graph),
                'drc': run_design_audit(raw_graph),
                'racks': rack_inventory(raw_graph),
            }

    def add_share_comment(self, token, data, ip=''):
        with self.lock:
            entry = self.shares.get(token)
            if not entry:
                raise AuthError('Ссылка не найдена или отозвана', 404)
            if entry.get('expiresAt') and time.time() > entry['expiresAt']:
                raise AuthError('Срок действия ссылки истёк', 410)
            if entry.get('permission') != 'comment':
                raise AuthError('Эта ссылка открыта только для просмотра (без замечаний)', 403)
            author = str(data.get('author') or 'Гость').strip()[:48] or 'Гость'
            text = str(data.get('text') or '').strip()[:600]
            if not text:
                raise AuthError('Введите текст замечания')
            comment = {
                'id': 'c-' + secrets.token_hex(4),
                'author': author,
                'text': text,
                'targetType': data.get('targetType') if data.get('targetType') in ('node', 'link', 'canvas') else 'canvas',
                'targetId': str(data.get('targetId') or '')[:48],
                'targetLabel': str(data.get('targetLabel') or '')[:64],
                'x': max(0, min(16384, int(data.get('x', 160)))) if data.get('x') is not None else None,
                'y': max(0, min(16384, int(data.get('y', 160)))) if data.get('y') is not None else None,
                'resolved': False,
                'created': _now_iso(),
            }
            entry.setdefault('comments', []).append(comment)
            if len(entry['comments']) > 200:
                entry['comments'] = entry['comments'][-200:]
            self._save_shares_locked()
            title = entry['title']
        if self.notifier:
            where = f" ({comment['targetLabel']})" if comment['targetLabel'] else ''
            self.notifier.emit(
                'audit_alert',
                f'Новое замечание по ссылке «{title}»',
                f'Автор: {author}{where}\nТекст: {text}\nIP: {ip}',
            )
        return comment

    def update_share_comment(self, token, cid, data, user):
        with self.lock:
            entry = self.shares.get(token)
            if not entry:
                raise AuthError('Ссылка не найдена', 404)
            if user['role'] != 'admin' and entry['ownerId'] != user['id']:
                raise AuthError('Нет прав на изменение замечаний этой ссылки', 403)
            c = next((item for item in entry.get('comments', []) if item['id'] == cid), None)
            if not c:
                raise AuthError('Замечание не найдено', 404)
            if 'resolved' in data:
                c['resolved'] = bool(data['resolved'])
            self._save_shares_locked()
            return c

    def delete_share_comment(self, token, cid, user):
        with self.lock:
            entry = self.shares.get(token)
            if not entry:
                raise AuthError('Ссылка не найдена', 404)
            if user['role'] != 'admin' and entry['ownerId'] != user['id']:
                raise AuthError('Нет прав на удаление замечаний этой ссылки', 403)
            entry['comments'] = [item for item in entry.get('comments', []) if item['id'] != cid]
            self._save_shares_locked()
