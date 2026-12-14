"""Physical production network topology, device access profiles, and live port/SNMP/REST monitoring."""

import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import hashlib
import json
import re
import secrets
import socket
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.request

from auth_notify import AuthError
from design_catalog import DESIGN_MODELS
from design_engine import (
    new_link,
    validate_design_link_fields,
    validate_design_node_fields,
)
from mcp_server import run_password_ssh
from models_catalog import MIKROTIK_MODELS, VENDOR_MODELS
from racks import detach_rack_nodes, is_rack, mutate_racks, preserve_rack_position, rack_inventory
from real_discovery import (
    apply_discovered_topology,
    connect_exact_ports,
    extract_phys_port,
    find_matching_node,
    linked_ports,
    match_device_model,
    scan_real_network,
    sync_named_ports,
    sync_node_ports_from_live_ifaces,
)

ACCESS_PROTOCOLS = ('mikrotik-api', 'mikrotik-rest', 'mikrotik-ssh', 'snmp-v2c', 'tcp-ping')
HOST_RE = re.compile(r'^[A-Za-z0-9._:-]{1,128}$')
READ_ONLY_DIAGNOSTICS = {
    '/ip/address/print': ('ip/address', '/ip address print without-paging'),
    '/interface/print': ('interface', '/interface print without-paging'),
    '/ip/neighbor/print': ('ip/neighbor', '/ip neighbor print without-paging'),
    '/ip/route/print': ('ip/route', '/ip route print without-paging'),
    '/system/resource/print': ('system/resource', '/system resource print without-paging'),
    '/log/print': ('log', '/log print without-paging'),
}


def _now_iso():
    return datetime.now(timezone.utc).isoformat()


# ---------- Minimal pure-Python SNMP v2c UDP client (no external dependencies) ----------
def _ber_len(n):
    if n < 0x80:
        return bytes([n])
    raw = n.to_bytes((n.bit_length() + 7) // 8, 'big')
    return bytes([0x80 | len(raw)]) + raw


def _ber_tlv(tag, val):
    return bytes([tag]) + _ber_len(len(val)) + val


def _ber_int(v):
    if v == 0:
        return _ber_tlv(0x02, b'\x00')
    neg = v < 0
    raw = v.to_bytes((v.bit_length() + 8) // 8, 'big', signed=True)
    if not neg and len(raw) > 1 and raw[0] == 0 and (raw[1] & 0x80) == 0:
        raw = raw[1:]
    return _ber_tlv(0x02, raw)


def _ber_oid(oid_str):
    parts = [int(x) for x in oid_str.strip('.').split('.') if x]
    if len(parts) < 2:
        raise ValueError(f'Invalid OID: {oid_str}')
    out = bytearray([parts[0] * 40 + parts[1]])
    for sub in parts[2:]:
        if sub == 0:
            out.append(0)
            continue
        enc = []
        while sub > 0:
            enc.append(sub & 0x7F)
            sub >>= 7
        enc.reverse()
        for i, b in enumerate(enc):
            out.append(b | (0x80 if i < len(enc) - 1 else 0))
    return _ber_tlv(0x06, bytes(out))


def _read_len(buf, idx):
    b = buf[idx]
    if b < 0x80:
        return b, idx + 1
    n = b & 0x7F
    return int.from_bytes(buf[idx + 1:idx + 1 + n], 'big'), idx + 1 + n


def _decode_tlv(buf, idx=0):
    tag = buf[idx]
    length, pos = _read_len(buf, idx + 1)
    end = pos + length
    val = buf[pos:end]
    return tag, val, end


def _decode_oid(val):
    if not val:
        return ''
    first = val[0]
    parts = [first // 40, first % 40]
    cur = 0
    for b in val[1:]:
        cur = (cur << 7) | (b & 0x7F)
        if not (b & 0x80):
            parts.append(cur)
            cur = 0
    return '.'.join(str(p) for p in parts)


def _decode_snmp_value(tag, val):
    if tag in (0x02, 0x41, 0x42, 0x43):  # INTEGER, Counter32, Gauge32, TimeTicks
        return int.from_bytes(val, 'big', signed=(tag == 0x02))
    if tag == 0x46:  # Counter64
        return int.from_bytes(val, 'big', signed=False)
    if tag == 0x04:  # OCTET STRING
        return val.decode('utf-8', errors='replace')
    if tag == 0x06:
        return _decode_oid(val)
    return None


def _snmp_packet(community, pdu_tag, req_id, oid_strs):
    vbs = b''.join(_ber_tlv(0x30, _ber_oid(o) + b'\x05\x00') for o in oid_strs)
    pdu = _ber_tlv(pdu_tag, _ber_int(req_id) + _ber_int(0) + _ber_int(0) + _ber_tlv(0x30, vbs))
    return _ber_tlv(0x30, _ber_int(1) + _ber_tlv(0x04, community.encode('utf-8')) + pdu)


def _snmp_parse_response(data):
    tag, msg, _ = _decode_tlv(data, 0)
    if tag != 0x30:
        return []
    _, _, p = _decode_tlv(msg, 0)  # version
    _, _, p = _decode_tlv(msg, p)  # community
    _, pdu, _ = _decode_tlv(msg, p)
    _, _, p = _decode_tlv(pdu, 0)  # req_id
    _, err_s, p = _decode_tlv(pdu, p)
    if int.from_bytes(err_s, 'big', signed=True) != 0:
        return []
    _, _, p = _decode_tlv(pdu, p)  # err_idx
    _, vblist, _ = _decode_tlv(pdu, p)
    res = []
    vp = 0
    while vp < len(vblist):
        _, vb, vp = _decode_tlv(vblist, vp)
        _, oid_b, op = _decode_tlv(vb, 0)
        vtag, vval, _ = _decode_tlv(vb, op)
        if vtag in (0x80, 0x81, 0x82):  # noSuchObject / endOfMibView
            continue
        res.append((_decode_oid(oid_b), _decode_snmp_value(vtag, vval)))
    return res


def snmp_v2_get(host, port, community, oids, timeout=2.0):
    pkt = _snmp_packet(community, 0xA0, secrets.randbelow(1000000) + 1, oids)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout)
        sock.sendto(pkt, (host, port))
        resp, _ = sock.recvfrom(8192)
    return dict(_snmp_parse_response(resp))


def snmp_v2_walk(host, port, community, base_oid, max_rows=64, timeout=2.0):
    rows = {}
    cur = base_oid
    req_id = secrets.randbelow(1000000) + 1
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout)
        for _ in range(max_rows):
            req_id += 1
            sock.sendto(_snmp_packet(community, 0xA1, req_id, [cur]), (host, port))
            try:
                resp, _ = sock.recvfrom(8192)
            except OSError:
                break
            pairs = _snmp_parse_response(resp)
            if not pairs:
                break
            oid, val = pairs[0]
            if not oid.startswith(base_oid + '.') or oid == cur:
                break
            rows[oid[len(base_oid) + 1:]] = val
            cur = oid
    return rows


# ---------- Real Network Manager ----------
class RealNetworkManager:
    """Manages real physical topology graph, device credentials, and live port/health monitoring."""

    def __init__(self, store, notifier=None):
        self.store = store
        self.notifier = notifier
        self.lock = threading.RLock()
        self.graph = self.store.seed('real_graph', self._default_graph)
        self.live = {}  # slot -> latest live monitor dict
        self._prev_counters = {}
        self._last_poll = {}
        self._stop = threading.Event()
        self._bg = threading.Thread(target=self._poll_loop, daemon=True)
        self._bg.start()

    @staticmethod
    def _default_graph():
        return {'nodes': [], 'links': [], 'groups': [], 'notes': [], 'uiMode': 'design', 'next_id': 1}

    def close(self):
        self._stop.set()
        self._bg.join(timeout=10)

    def _commit_graph(self, graph):
        self.store.set('real_graph', graph)
        self.graph = graph

    def _save_locked(self):
        self.store.set('real_graph', self.graph)

    def rack_view(self, request=None):
        with self.lock:
            if request is None:
                return rack_inventory(self.graph)
            graph, selected = mutate_racks(self.graph, request)
            inventory = rack_inventory(graph)
            self._commit_graph(graph)
            return {**inventory, 'selectedRackId': selected, 'snapshot': self.snapshot()}

    @staticmethod
    def _sanitize_access(data):
        if not isinstance(data, dict):
            return None
        proto = str(data.get('protocol') or 'tcp-ping').strip()
        if proto not in ACCESS_PROTOCOLS:
            raise AuthError(f'Протокол доступа: {", ".join(ACCESS_PROTOCOLS)}')
        host = str(data.get('host') or '').strip()
        if host and not HOST_RE.fullmatch(host):
            raise AuthError('Некорректный IP-адрес или доменное имя устройства')
        port_raw = data.get('port')
        default_port = {
            'mikrotik-api': 8728,
            'mikrotik-rest': 443,
            'mikrotik-ssh': 22,
            'snmp-v2c': 161,
        }.get(proto, 22)
        if port_raw in (None, '', 0):
            port = default_port
        else:
            try:
                port = int(port_raw)
            except (TypeError, ValueError) as exc:
                raise AuthError('Некорректный TCP/UDP порт') from exc
            if not 1 <= port <= 65535:
                raise AuthError('Порт должен быть от 1 до 65535')
        return {
            'protocol': proto,
            'host': host,
            'port': port,
            'useHttps': bool(data.get('useHttps', port == 443)),
            'username': str(data.get('username') or 'admin').strip()[:64],
            'password': data.get('password'),
            'snmpCommunity': str(data.get('snmpCommunity') or 'public').strip()[:64],
            'pollEnabled': bool(data.get('pollEnabled', bool(host))),
        }

    @staticmethod
    def _sanitize_alerts(data):
        if not isinstance(data, dict):
            return None
        raw_ports = data.get('watchPorts', [])
        if isinstance(raw_ports, str):
            raw_ports = [p.strip() for p in re.split(r'[,\s;]+', raw_ports) if p.strip()]
        watch_ports = [str(p).strip()[:32] for p in (raw_ports or []) if str(p).strip()][:32]
        def _bound_int(val, hi):
            try:
                return max(0, min(hi, int(val or 0)))
            except (TypeError, ValueError):
                return 0
        return {
            'notifyDown': bool(data.get('notifyDown', True)),
            'notifyRecovery': bool(data.get('notifyRecovery', True)),
            'watchAllUpPorts': bool(data.get('watchAllUpPorts', False)),
            'watchPorts': watch_ports,
            'cpuThreshold': _bound_int(data.get('cpuThreshold', 0), 100),
            'tempThreshold': _bound_int(data.get('tempThreshold', 0), 150),
        }

    @staticmethod
    def _public_access(acc):
        if not acc:
            return None
        return {
            'protocol': acc.get('protocol', 'tcp-ping'),
            'host': acc.get('host', ''),
            'port': acc.get('port', 22),
            'useHttps': bool(acc.get('useHttps')),
            'username': acc.get('username', ''),
            'hasPassword': bool(acc.get('password')),
            'password': '********' if acc.get('password') else '',
            'snmpCommunity': '********' if acc.get('snmpCommunity') else '',
            'hasCommunity': bool(acc.get('snmpCommunity')),
            'pollEnabled': bool(acc.get('pollEnabled')),
        }

    @staticmethod
    def _monitor_access(acc):
        return {
            'protocol': acc.get('protocol', 'tcp-ping'),
            'host': acc.get('host', ''),
            'port': acc.get('port', 22),
            'useHttps': bool(acc.get('useHttps')),
            'pollEnabled': bool(acc.get('pollEnabled')),
        }

    def get_graph(self):
        with self.lock:
            return json.loads(json.dumps(self.graph))

    def snapshot(self, strip_access=False, *, monitoring=False):
        with self.lock:
            nodes = []
            for n in self.graph.get('nodes', []):
                item = {k: v for k, v in n.items() if k != 'realAccess'}
                if not strip_access and n.get('realAccess'):
                    view = self._monitor_access if monitoring else self._public_access
                    item['realAccess'] = view(n['realAccess'])
                mon = self.live.get(n['id'])
                if mon:
                    item['liveMonitor'] = mon
                    item['status'] = 'running' if mon.get('online') else 'error'
                    if not mon.get('online') and mon.get('error'):
                        item['error'] = mon['error']
                else:
                    item['status'] = 'stopped'
                mid = item.get('model')
                m = MIKROTIK_MODELS.get(mid) or VENDOR_MODELS.get(mid) or DESIGN_MODELS.get(mid)
                if m:
                    item['modelInfo'] = {
                        'label': m['label'], 'note': m.get('note', ''), 'specs': m.get('specs'),
                        'category': m.get('category', ''), 'vendor': m.get('vendor', 'mikrotik'),
                        'hardware': m.get('hardware'),
                    }
                nodes.append(item)
            return {
                'nodes': nodes,
                'links': self.graph.get('links', []),
                'groups': self.graph.get('groups', []),
                'notes': self.graph.get('notes', []),
                'uiMode': self.graph.get('uiMode', 'design'),
                'scope': 'real',
                'captures': {},
                'linkStats': {},
            }

    # ---------- CRUD ----------
    def add_node(self, data):
        with self.lock:
            graph = self.get_graph()
            kind = data.get('kind', 'device')
            model_id = data.get('model')
            prof = MIKROTIK_MODELS.get(model_id) or VENDOR_MODELS.get(model_id) or DESIGN_MODELS.get(model_id)
            ports_cnt = max(1, min(54, int(data.get('ports') or (prof['ports'] if prof else 4))))
            slot = int(graph.get('next_id', 1))
            while any(n['id'] == slot for n in graph['nodes']):
                slot += 1
            name = str(data.get('name') or f'REAL-{slot}').strip()[:32]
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
            if 'realAccess' in data:
                acc = self._sanitize_access(data['realAccess'])
                if acc:
                    if acc.get('password') == '********':
                        acc['password'] = ''
                    node['realAccess'] = acc
            if 'realAlerts' in data:
                al = self._sanitize_alerts(data['realAlerts'])
                if al:
                    node['realAlerts'] = al
            try:
                df = validate_design_node_fields(data, node['ports'])
            except ValueError as exc:
                raise AuthError(str(exc)) from exc
            for k, v in df.items():
                if v is not None:
                    node[k] = v
            graph['nodes'].append(node)
            graph['next_id'] = slot + 1
            self._commit_graph(graph)
        return self.snapshot()

    def edit_node(self, slot, data):
        with self.lock:
            node = next((n for n in self.graph['nodes'] if n['id'] == slot), None)
            if not node:
                raise AuthError('Устройство не найдено', 404)
            before = node
            node = dict(node)
            if 'name' in data and str(data['name']).strip():
                node['name'] = str(data['name']).strip()[:32]
            if 'comment' in data:
                node['comment'] = str(data['comment'] or '').strip()[:500]
            if 'x' in data and 'y' in data:
                node['x'] = max(0, min(16384, int(data['x'])))
                node['y'] = max(0, min(16384, int(data['y'])))
            if 'groupId' in data:
                node.update(preserve_rack_position(node, self.graph.get('groups', [])))
                if data['groupId']:
                    node['groupId'] = str(data['groupId'])
                else:
                    node.pop('groupId', None)
            if 'realAccess' in data:
                old = node.get('realAccess') or {}
                if data['realAccess'] is None:
                    node.pop('realAccess', None)
                else:
                    acc = self._sanitize_access(data['realAccess'])
                    if acc is None:
                        raise AuthError('Некорректные настройки подключения')
                    if acc['password'] in (None, '', '********'):
                        acc['password'] = old.get('password', '')
                    if data['realAccess'].get('snmpCommunity') in (None, '', '********') and old.get('snmpCommunity'):
                        acc['snmpCommunity'] = old['snmpCommunity']
                    node['realAccess'] = acc
            if 'realAlerts' in data:
                if data['realAlerts'] is None:
                    node.pop('realAlerts', None)
                else:
                    node['realAlerts'] = self._sanitize_alerts(data['realAlerts'])
            try:
                df = validate_design_node_fields(data, node['ports'])
            except ValueError as exc:
                raise AuthError(str(exc)) from exc
            for k, v in df.items():
                if v is None:
                    node.pop(k, None)
                else:
                    node[k] = v
            graph = {**self.graph, 'nodes': [node if n is before else n for n in self.graph['nodes']]}
            self._commit_graph(graph)
            if 'realAccess' in data:
                self._clear_changed_target(slot, old, node.get('realAccess') or {})
        return self.snapshot()

    def move_nodes(self, positions):
        with self.lock:
            graph = self.get_graph()
            by_id = {n['id']: n for n in graph['nodes']}
            for item in (positions or []):
                nid = item.get('id')
                if nid in by_id:
                    by_id[nid]['x'] = max(0, min(16384, int(item.get('x', 0))))
                    by_id[nid]['y'] = max(0, min(16384, int(item.get('y', 0))))
            self._commit_graph(graph)
        return self.snapshot()

    def delete_nodes(self, ids):
        id_set = set(ids or [])
        with self.lock:
            graph = self.get_graph()
            graph['nodes'] = [n for n in graph['nodes'] if n['id'] not in id_set]
            graph['links'] = [l for l in graph['links'] if l['a'][0] not in id_set and l['b'][0] not in id_set]
            self._commit_graph(graph)
            for sid in id_set:
                self._clear_poll_state(sid)
        return self.snapshot()

    def _clear_poll_state(self, slot):
        self.live.pop(slot, None)
        self._last_poll.pop(slot, None)
        for key in [k for k in self._prev_counters if k[0] == slot]:
            del self._prev_counters[key]

    def _clear_changed_target(self, slot, old, new):
        fields = ('host', 'port', 'protocol', 'username', 'password', 'snmpCommunity', 'useHttps')
        if any(old.get(field) != new.get(field) for field in fields):
            self._clear_poll_state(slot)

    def add_link(self, data):
        with self.lock:
            link = new_link(self.graph, data, AuthError)
            graph = {**self.graph, 'links': [*self.graph['links'], link]}
            self._commit_graph(graph)
        return self.snapshot()

    def edit_link(self, link_id, data):
        with self.lock:
            graph = self.get_graph()
            link = next((l for l in graph['links'] if l['id'] == link_id), None)
            if not link:
                raise AuthError('Кабель не найден', 404)
            try:
                upd = validate_design_link_fields(data, include_state=True)
            except ValueError as exc:
                raise AuthError(str(exc)) from exc
            for k, v in upd.items():
                if v is None or v == 'auto':
                    link.pop(k, None)
                else:
                    link[k] = v
            self._commit_graph(graph)
        return self.snapshot()

    def delete_link(self, link_id):
        with self.lock:
            graph = self.get_graph()
            graph['links'] = [l for l in graph['links'] if l['id'] != link_id]
            if len(graph['links']) == len(self.graph['links']):
                raise AuthError('Кабель не найден', 404)
            self._commit_graph(graph)
        return self.snapshot()

    def add_note(self, data):
        with self.lock:
            graph = self.get_graph()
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
            graph.setdefault('notes', []).append(note)
            self._commit_graph(graph)
            return note, self.snapshot()

    def edit_note(self, nid, data):
        with self.lock:
            graph = self.get_graph()
            note = next((n for n in graph.get('notes', []) if n['id'] == nid), None)
            if not note:
                raise AuthError('Заметка не найдена', 404)
            if 'text' in data and str(data['text']).strip():
                note['text'] = str(data['text']).strip()[:400]
            if data.get('color') in ('yellow', 'blue', 'green', 'pink'):
                note['color'] = data['color']
            if 'x' in data and 'y' in data:
                note['x'] = max(0, min(16384, int(data['x'])))
                note['y'] = max(0, min(16384, int(data['y'])))
            self._commit_graph(graph)
        return self.snapshot()

    def delete_note(self, nid):
        with self.lock:
            graph = self.get_graph()
            graph['notes'] = [n for n in graph.get('notes', []) if n['id'] != nid]
            self._commit_graph(graph)
        return self.snapshot()

    def set_ui_mode(self, mode):
        with self.lock:
            graph = self.get_graph()
            graph['uiMode'] = mode if mode in ('lab', 'design') else 'design'
            self._commit_graph(graph)
        return self.snapshot()

    def edit_group(self, gid, data):
        with self.lock:
            graph = self.get_graph()
            grp = next((g for g in graph.get('groups', []) if g['id'] == gid), None)
            if not grp:
                raise AuthError('Подкарта не найдена', 404)
            if 'name' in data and str(data['name']).strip():
                if is_rack(grp):
                    grp['kind'] = 'rack'
                grp['name'] = str(data['name']).strip()[:48]
            if 'comment' in data:
                grp['comment'] = str(data['comment'] or '').strip()[:500]
            if 'x' in data and 'y' in data:
                grp['x'] = max(0, min(16384, int(data['x'])))
                grp['y'] = max(0, min(16384, int(data['y'])))
            if 'expanded' in data:
                grp['expanded'] = bool(data['expanded'])
            self._commit_graph(graph)
        return self.snapshot()

    def delete_group(self, gid):
        with self.lock:
            graph = self.get_graph()
            grp = next((g for g in graph.get('groups', []) if g['id'] == gid), None)
            if not grp:
                raise AuthError('Подкарта не найдена', 404)
            parent = grp.get('parentId')
            graph['nodes'] = detach_rack_nodes(graph, gid)
            graph['groups'] = [g for g in graph.get('groups', []) if g['id'] != gid]
            for n in graph.get('nodes', []):
                if n.get('groupId') == gid:
                    if parent:
                        n['groupId'] = parent
                    else:
                        n.pop('groupId', None)
            self._commit_graph(graph)
        return self.snapshot()

    def add_group(self, data):
        with self.lock:
            graph = self.get_graph()
            name = str(data.get('name') or '').strip()[:48]
            if not name:
                raise AuthError('Укажите название шкафа / узла связи')
            grp = {
                'id': 'g-' + secrets.token_hex(4),
                'name': name,
                'comment': str(data.get('comment') or '').strip()[:500],
                'x': max(0, min(16384, int(data.get('x', 200)))),
                'y': max(0, min(16384, int(data.get('y', 200)))),
                'kind': 'submap',
            }
            graph.setdefault('groups', []).append(grp)
            for nid in (data.get('nodeIds') or []):
                for n in graph['nodes']:
                    if n['id'] == nid:
                        n.update(preserve_rack_position(n, graph['groups']))
                        n['groupId'] = grp['id']
            self._commit_graph(graph)
            return grp, self.snapshot()

    # ---------- Live Hardware Monitoring (MikroTik REST / SNMP v2c / TCP+ICMP) ----------
    @staticmethod
    def _ping_rtt(host):
        t0 = time.monotonic()
        try:
            res = subprocess.run(['ping', '-c', '1', '-W', '1', host], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=3)
            if res.returncode == 0:
                m = re.search(rb'time=([0-9.]+)', res.stdout)
                return True, round(float(m.group(1)) if m else (time.monotonic() - t0) * 1000, 1)
        except Exception:
            pass
        return False, None

    @staticmethod
    def _mikrotik_rest(acc, path):
        scheme = 'https' if acc.get('useHttps') or acc.get('port') == 443 else 'http'
        url = f"{scheme}://{acc['host']}:{acc['port']}/rest/{path}"
        token = base64.b64encode(f"{acc.get('username', 'admin')}:{acc.get('password') or ''}".encode()).decode()
        req = urllib.request.Request(url, headers={'Authorization': f'Basic {token}', 'Accept': 'application/json'})
        ctx = ssl._create_unverified_context() if scheme == 'https' else None
        with urllib.request.urlopen(req, timeout=4, context=ctx) as resp:
            return json.loads(resp.read().decode('utf-8'))

    @staticmethod
    def _ros_api_exec(acc, commands):
        """Native MikroTik RouterOS Binary API (port 8728 or 8729 TLS)."""
        def encode_len(n):
            if n < 0x80:
                return bytes([n])
            if n < 0x4000:
                n |= 0x8000
                return bytes([(n >> 8) & 0xFF, n & 0xFF])
            if n < 0x200000:
                n |= 0xC00000
                return bytes([(n >> 16) & 0xFF, (n >> 8) & 0xFF, n & 0xFF])
            n |= 0xE0000000
            return bytes([(n >> 24) & 0xFF, (n >> 16) & 0xFF, (n >> 8) & 0xFF, n & 0xFF])

        def write_sentence(sock, words):
            buf = bytearray()
            for w in words:
                b = w.encode('utf-8')
                buf.extend(encode_len(len(b)))
                buf.extend(b)
            buf.append(0)
            sock.sendall(bytes(buf))

        def read_exact(sock, n):
            out = bytearray()
            while len(out) < n:
                chunk = sock.recv(n - len(out))
                if not chunk:
                    raise RuntimeError('RouterOS API закрыл соединение')
                out.extend(chunk)
            return bytes(out)

        def read_len(sock):
            b0 = read_exact(sock, 1)[0]
            if b0 < 0x80:
                return b0
            if (b0 & 0xC0) == 0x80:
                return ((b0 & 0x3F) << 8) | read_exact(sock, 1)[0]
            if (b0 & 0xE0) == 0xC0:
                r = read_exact(sock, 2)
                return ((b0 & 0x1F) << 16) | (r[0] << 8) | r[1]
            r = read_exact(sock, 3)
            return ((b0 & 0x0F) << 24) | (r[0] << 16) | (r[1] << 8) | r[2]

        def read_reply(sock):
            rows = []
            while True:
                words = []
                while True:
                    ln = read_len(sock)
                    if ln == 0:
                        break
                    words.append(read_exact(sock, ln).decode('utf-8', errors='replace'))
                if not words:
                    continue
                tag = words[0]
                attrs = {}
                for w in words[1:]:
                    if w.startswith('='):
                        k, _, v = w[1:].partition('=')
                        attrs[k] = v
                if tag == '!re':
                    rows.append(attrs)
                elif tag in ('!trap', '!fatal'):
                    raise RuntimeError(attrs.get('message') or 'RouterOS API error')
                elif tag == '!done':
                    return rows

        raw_sock = socket.create_connection((acc['host'], int(acc.get('port') or 8728)), timeout=4)
        sock = raw_sock
        if acc.get('useHttps') or int(acc.get('port') or 8728) == 8729:
            ctx = ssl._create_unverified_context()
            sock = ctx.wrap_socket(raw_sock, server_hostname=acc['host'])
        sock.settimeout(4)
        try:
            write_sentence(sock, ['/login', f"=name={acc.get('username', 'admin')}", f"=password={acc.get('password') or ''}"])
            login_rows = read_reply(sock)
            if login_rows and login_rows[0].get('ret'):
                chal = bytes.fromhex(login_rows[0]['ret'])
                digest = hashlib.md5(b'\x00' + (acc.get('password') or '').encode('utf-8') + chal).hexdigest()
                write_sentence(sock, ['/login', f"=name={acc.get('username', 'admin')}", f'=response=00{digest}'])
                read_reply(sock)
            results = []
            for cmd in commands:
                write_sentence(sock, cmd)
                results.append(read_reply(sock))
            return results
        finally:
            try:
                sock.close()
            except OSError:
                pass

    @staticmethod
    def _mikrotik_ssh(acc, cmd):
        pw = acc.get('password') or ''
        argv = [
            'ssh',
            '-o', 'StrictHostKeyChecking=no', '-o', 'UserKnownHostsFile=/dev/null',
            '-o', 'PubkeyAuthentication=no', '-o', 'PreferredAuthentications=password',
            '-o', 'ConnectTimeout=4', '-p', str(int(acc.get('port') or 22)),
            f"{acc.get('username', 'admin')}@{acc['host']}", cmd,
        ]
        try:
            res = run_password_ssh(argv, pw, timeout=8)
        except FileNotFoundError as exc:
            raise RuntimeError('Пакет sshpass не установлен на сервере') from exc
        if res.returncode != 0:
            raise RuntimeError((res.stderr or res.stdout).strip() or f'SSH code {res.returncode}')
        return res.stdout

    @staticmethod
    def _parse_mem_pct(total_raw, free_raw):
        try:
            tot = int(total_raw or 0)
            free = int(free_raw or 0)
            if tot > 0:
                return round((tot - free) * 100 / tot)
        except (TypeError, ValueError):
            pass
        return None

    @staticmethod
    def _octet_delta(cur, prev, bits, dt, speed_mbps):
        if bits == 32:
            modulus = 1 << 32
            if speed_mbps and speed_mbps * 1_000_000 * dt >= modulus * 8:
                return None  # Cannot recover the number of wraps at this sampling interval.
            return (cur - prev) % modulus
        return cur - prev if cur >= prev else None

    def _apply_rate_deltas(self, slot, ports_dict):
        now_ts = time.monotonic()
        with self.lock:
            for nm, pdata in ports_dict.items():
                discontinuity = pdata.get('counterDiscontinuity')
                for direction in ('rx', 'tx'):
                    count = pdata.get(f'{direction}Bytes')
                    if count is None:
                        continue
                    bits = pdata.get(f'{direction}CounterBits', 64)
                    key = (slot, nm, direction)
                    prev = self._prev_counters.get(key)
                    if prev is None or prev[2:] != (bits, discontinuity):
                        self._prev_counters[key] = (now_ts, count, bits, discontinuity)
                        continue
                    dt = now_ts - prev[0]
                    if dt < 0.5:
                        continue
                    self._prev_counters[key] = (now_ts, count, bits, discontinuity)
                    delta = self._octet_delta(count, prev[1], bits, dt, pdata.get('speedMbps'))
                    if delta is not None:
                        pdata[f'{direction}Bps'] = int(delta * 8 / dt)

    def _probe_device(self, node):
        acc = node.get('realAccess') or {}
        host = (acc.get('host') or '').strip()
        if not host:
            return None
        proto = acc.get('protocol', 'tcp-ping')
        port = int(acc.get('port') or 22)
        ping_ok, rtt = self._ping_rtt(host)
        out = {
            'online': False,
            'rttMs': rtt,
            'protocol': proto,
            'ports': {},
            'checkedAt': _now_iso(),
        }
        try:
            if proto == 'mikrotik-api':
                t0 = time.monotonic()
                sys_rows, if_rows = self._ros_api_exec(acc, [['/system/resource/print'], ['/interface/print']])
                out['rttMs'] = out['rttMs'] or round((time.monotonic() - t0) * 1000, 1)
                if sys_rows:
                    r0 = sys_rows[0]
                    out['cpuLoad'] = int(r0.get('cpu-load', 0))
                    out['uptime'] = r0.get('uptime', '')
                    out['version'] = r0.get('version', '')
                    out['boardName'] = r0.get('board-name', '')
                    mem_pct = self._parse_mem_pct(r0.get('total-memory'), r0.get('free-memory'))
                    if mem_pct is not None:
                        out['memPct'] = mem_pct
                try:
                    (h_rows,) = self._ros_api_exec(acc, [['/system/health/print']])
                    for hr in h_rows:
                        nm_h = (hr.get('name') or '').lower()
                        val_h = hr.get('value') or hr.get('temperature') or hr.get('voltage')
                        if val_h is not None:
                            if 'temp' in nm_h or 'temperature' in hr:
                                out.setdefault('temperature', str(val_h))
                            elif 'volt' in nm_h or 'voltage' in hr:
                                out.setdefault('voltage', str(val_h))
                except Exception:
                    pass
                for iface in if_rows:
                    nm = iface.get('name') or iface.get('default-name')
                    if nm:
                        out['ports'][nm] = {
                            'up': iface.get('running') == 'true',
                            'disabled': iface.get('disabled') == 'true',
                            'defaultName': iface.get('default-name', ''),
                            'mac': iface.get('mac-address', ''),
                            'type': iface.get('type', ''),
                            'rxBytes': int(iface.get('rx-byte') or 0),
                            'txBytes': int(iface.get('tx-byte') or 0),
                            'comment': iface.get('comment', ''),
                        }
                out['online'] = True
            elif proto == 'mikrotik-ssh':
                t0 = time.monotonic()
                raw = self._mikrotik_ssh(acc, ':put "===RES==="; /system resource print without-paging; :put "===IF==="; /interface print terse without-paging')
                out['rttMs'] = out['rttMs'] or round((time.monotonic() - t0) * 1000, 1)
                res_part, _, if_part = raw.partition('===IF===')
                for label, key in (('uptime:', 'uptime'), ('version:', 'version'), ('board-name:', 'boardName')):
                    m = re.search(rf'{label}\s*(.+)', res_part)
                    if m:
                        out[key] = m.group(1).strip()
                m_cpu = re.search(r'cpu-load:\s*(\d+)%', res_part)
                if m_cpu:
                    out['cpuLoad'] = int(m_cpu.group(1))
                for line in if_part.splitlines():
                    m_name = re.search(r'name=(\S+)', line)
                    if m_name:
                        m_def = re.search(r'default-name=(\S+)', line)
                        flags = line[:6]
                        out['ports'][m_name.group(1)] = {
                            'up': 'R' in flags,
                            'disabled': 'X' in flags,
                            'defaultName': m_def.group(1) if m_def else '',
                        }
                out['online'] = True
            elif proto == 'mikrotik-rest':
                t0 = time.monotonic()
                res_sys = self._mikrotik_rest(acc, 'system/resource')
                out['rttMs'] = out['rttMs'] or round((time.monotonic() - t0) * 1000, 1)
                if isinstance(res_sys, dict):
                    out['cpuLoad'] = int(res_sys.get('cpu-load', 0))
                    out['uptime'] = res_sys.get('uptime', '')
                    out['version'] = res_sys.get('version', '')
                    out['boardName'] = res_sys.get('board-name', '')
                    mem_pct = self._parse_mem_pct(res_sys.get('total-memory'), res_sys.get('free-memory'))
                    if mem_pct is not None:
                        out['memPct'] = mem_pct
                try:
                    h_list = self._mikrotik_rest(acc, 'system/health')
                    if isinstance(h_list, list):
                        for hr in h_list:
                            nm_h = str(hr.get('name') or '').lower()
                            if 'temp' in nm_h and hr.get('value') is not None:
                                out.setdefault('temperature', str(hr['value']))
                            elif 'volt' in nm_h and hr.get('value') is not None:
                                out.setdefault('voltage', str(hr['value']))
                except Exception:
                    pass
                ifaces = self._mikrotik_rest(acc, 'interface')
                if isinstance(ifaces, list):
                    for iface in ifaces:
                        nm = iface.get('name') or iface.get('default-name')
                        if nm:
                            out['ports'][nm] = {
                                'up': str(iface.get('running', '')).lower() == 'true',
                                'disabled': str(iface.get('disabled', '')).lower() == 'true',
                                'defaultName': iface.get('default-name', ''),
                                'mac': iface.get('mac-address', ''),
                                'type': iface.get('type', ''),
                                'rxBytes': int(iface.get('rx-byte') or 0),
                                'txBytes': int(iface.get('tx-byte') or 0),
                                'comment': iface.get('comment', ''),
                            }
                out['online'] = True
            elif proto == 'snmp-v2c':
                comm = acc.get('snmpCommunity') or 'public'
                t0 = time.monotonic()
                sys_info = snmp_v2_get(
                    host, port, comm,
                    ['1.3.6.1.2.1.1.5.0', '1.3.6.1.2.1.1.3.0', '1.3.6.1.2.1.1.1.0', '1.3.6.1.2.1.1.2.0'],
                    timeout=2.2,
                )
                out['rttMs'] = out['rttMs'] or round((time.monotonic() - t0) * 1000, 1)
                if not sys_info:
                    raise RuntimeError('Нет ответа SNMP v2c (проверьте IP, UDP 161 и community)')
                sys_oid = str(sys_info.get('1.3.6.1.2.1.1.2.0') or '')
                sys_descr = str(sys_info.get('1.3.6.1.2.1.1.1.0') or '')
                out['sysObjectId'] = sys_oid
                ticks = sys_info.get('1.3.6.1.2.1.1.3.0')
                if isinstance(ticks, int):
                    secs = ticks // 100
                    out['uptime'] = f'{secs // 86400}d {(secs % 86400) // 3600}h {(secs % 3600) // 60}m'
                if sys_descr:
                    parts_d = sys_descr.split()
                    out['boardName'] = parts_d[0] if sys_oid.startswith('1.3.6.1.4.1.41112') and parts_d else sys_descr[:80]
                    if sys_oid.startswith('1.3.6.1.4.1.41112') and len(parts_d) >= 2:
                        out['version'] = parts_d[1]
                cpus = snmp_v2_walk(host, port, comm, '1.3.6.1.2.1.25.3.3.1.2', max_rows=12, timeout=0.9)
                cpu_vals = [v for v in cpus.values() if isinstance(v, int)]
                if cpu_vals:
                    out['cpuLoad'] = round(sum(cpu_vals) / len(cpu_vals))
                descrs = snmp_v2_walk(host, port, comm, '1.3.6.1.2.1.2.2.1.2', max_rows=48, timeout=1.2)
                admins = snmp_v2_walk(host, port, comm, '1.3.6.1.2.1.2.2.1.7', max_rows=48, timeout=1.0)
                opers = snmp_v2_walk(host, port, comm, '1.3.6.1.2.1.2.2.1.8', max_rows=48, timeout=1.0)
                speeds = snmp_v2_walk(host, port, comm, '1.3.6.1.2.1.2.2.1.5', max_rows=48, timeout=1.0)
                hc_in = snmp_v2_walk(host, port, comm, '1.3.6.1.2.1.31.1.1.1.6', max_rows=48, timeout=1.0)
                hc_out = snmp_v2_walk(host, port, comm, '1.3.6.1.2.1.31.1.1.1.10', max_rows=48, timeout=1.0)
                in_oct = snmp_v2_walk(host, port, comm, '1.3.6.1.2.1.2.2.1.10', max_rows=48, timeout=1.0) if set(descrs) - set(hc_in) else {}
                out_oct = snmp_v2_walk(host, port, comm, '1.3.6.1.2.1.2.2.1.16', max_rows=48, timeout=1.0) if set(descrs) - set(hc_out) else {}
                discontinuities = snmp_v2_walk(host, port, comm, '1.3.6.1.2.1.31.1.1.1.19', max_rows=48, timeout=0.8)
                aliases = snmp_v2_walk(host, port, comm, '1.3.6.1.2.1.31.1.1.1.18', max_rows=32, timeout=0.8)
                detected_vlans = set()
                for idx, name in descrs.items():
                    if not name:
                        continue
                    sname = str(name)
                    m_vlan = re.search(r'\.(\d{1,4})$', sname)
                    if m_vlan and 1 <= int(m_vlan.group(1)) <= 4094:
                        detected_vlans.add(int(m_vlan.group(1)))
                    op = opers.get(idx)
                    adm = admins.get(idx)
                    sp = speeds.get(idx)
                    rx_b = hc_in.get(idx, in_oct.get(idx))
                    tx_b = hc_out.get(idx, out_oct.get(idx))
                    out['ports'][sname] = {
                        'up': op == 1 if op is not None else None,
                        'disabled': adm == 2,
                        'speedMbps': int(sp // 1000000) if isinstance(sp, int) and sp > 0 else None,
                        'rxBytes': int(rx_b) if isinstance(rx_b, int) else None,
                        'txBytes': int(tx_b) if isinstance(tx_b, int) else None,
                        'rxCounterBits': 64 if idx in hc_in else 32,
                        'txCounterBits': 64 if idx in hc_out else 32,
                        'counterDiscontinuity': discontinuities.get(idx),
                        'comment': str(aliases.get(idx) or ''),
                    }
                if detected_vlans:
                    out['vlans'] = sorted(detected_vlans)
                # Ubiquiti UniFi Wi-Fi Radio & VAP SNMP MIB (1.3.6.1.4.1.41112.1.6.1)
                if sys_oid.startswith('1.3.6.1.4.1.41112'):
                    ubnt = snmp_v2_walk(host, port, comm, '1.3.6.1.4.1.41112.1.6.1', max_rows=80, timeout=1.0)
                    if ubnt:
                        radios = []
                        for r_idx in ('1', '2', '3'):
                            rname = ubnt.get(f'1.1.2.{r_idx}')
                            if not rname:
                                continue
                            rmode = str(ubnt.get(f'1.1.3.{r_idx}') or '')
                            band = '2.4 GHz' if 'g' in rmode else ('6 GHz' if '6' in rmode else '5 GHz')
                            radios.append({
                                'name': str(rname),
                                'band': band,
                                'cuPct': int(ubnt.get(f'1.1.6.{r_idx}') or 0),
                                'clients': int(ubnt.get(f'1.1.9.{r_idx}') or 0),
                            })
                        ssids = []
                        channels = []
                        for k, v in ubnt.items():
                            if k.startswith('2.1.6.') and isinstance(v, str) and v and not v.startswith('element-'):
                                if v not in ssids:
                                    ssids.append(v)
                            elif k.startswith('2.1.4.') and isinstance(v, int) and v > 0 and v not in channels:
                                channels.append(v)
                        out['wifi'] = {
                            'vendor': 'Ubiquiti UniFi',
                            'clients': sum(r['clients'] for r in radios),
                            'ssids': ssids,
                            'channels': channels,
                            'radios': radios,
                        }
                out['online'] = True
            else:
                t0 = time.monotonic()
                tcp_ok = False
                try:
                    with socket.create_connection((host, port), timeout=2.5):
                        tcp_ok = True
                        out['rttMs'] = out['rttMs'] or round((time.monotonic() - t0) * 1000, 1)
                except OSError:
                    tcp_ok = False
                out['online'] = bool(tcp_ok or ping_ok)
                if not out['online']:
                    out['error'] = f'Устройство {host} недоступно (ping и TCP:{port})'
        except Exception as exc:
            out['online'] = False
            out['error'] = str(exc)[:200]
        return out

    def poll_now(self, slot=None, *, automatic=False, monitoring=False):
        started = time.monotonic()
        with self.lock:
            targets = [
                json.loads(json.dumps(n))
                for n in self.graph.get('nodes', [])
                if (slot is None or n['id'] == slot) and (n.get('realAccess') or {}).get('host')
                and (not automatic or n['realAccess'].get('pollEnabled'))
            ]
        if not targets:
            return self.snapshot(monitoring=monitoring)
        results = {}
        with ThreadPoolExecutor(max_workers=min(10, len(targets))) as pool:
            futs = {pool.submit(self._probe_device, n): n for n in targets}
            for fut in as_completed(futs):
                n = futs[fut]
                try:
                    res = fut.result()
                except Exception as exc:
                    res = {'online': False, 'error': str(exc)[:200], 'ports': {}, 'checkedAt': _now_iso()}
                if res:
                    results[n['id']] = (n, res)
        with self.lock:
            current_nodes = {n['id']: n for n in self.graph.get('nodes', [])}
            for nid, (n, res) in results.items():
                current = current_nodes.get(nid)
                if (current is None or current.get('realAccess') != n.get('realAccess')
                        or started < self._last_poll.get(nid, 0)):
                    continue
                self._last_poll[nid] = started
                n = current
                prev = self.live.get(nid)
                if res.get('online') and res.get('ports'):
                    self._apply_rate_deltas(nid, res['ports'])
                elif not res.get('online'):
                    for key in [k for k in self._prev_counters if k[0] == nid]:
                        del self._prev_counters[key]
                self.live[nid] = res
                if not self.notifier:
                    continue
                al = n.get('realAlerts') or {}
                host_str = (n.get('realAccess') or {}).get('host') or ''
                if prev and prev.get('online') and not res.get('online') and al.get('notifyDown', True):
                    self.notifier.emit(
                        'node_error',
                        f'Потеряна связь с устройством {n["name"]}',
                        f'Хост: {host_str}\nОшибка: {res.get("error") or "таймаут"}',
                        dedup_key=f'real_down:{nid}',
                        cooldown_sec=180,
                    )
                elif prev and not prev.get('online') and res.get('online') and al.get('notifyRecovery', True):
                    self.notifier.emit(
                        'node_recovered',
                        f'Восстановлена связь с устройством {n["name"]}',
                        f'Хост: {host_str} снова онлайн (RTT {res.get("rttMs") or "—"} мс)',
                        dedup_key=f'real_up:{nid}',
                        cooldown_sec=60,
                    )
                if prev and prev.get('online') and res.get('online'):
                    watch_all = bool(al.get('watchAllUpPorts'))
                    watch_set = {p.lower() for p in (al.get('watchPorts') or [])}
                    if watch_all or watch_set:
                        prev_ports = prev.get('ports') or {}
                        cur_ports = res.get('ports') or {}
                        for pname, pinfo in cur_ports.items():
                            def_name = (pinfo.get('defaultName') or '').lower()
                            if not watch_all and pname.lower() not in watch_set and def_name not in watch_set:
                                continue
                            pprev = prev_ports.get(pname)
                            if pprev and pprev.get('up') is True and pinfo.get('up') is False:
                                self.notifier.emit(
                                    'node_error',
                                    f'Упал порт {pname} на {n["name"]}',
                                    f'Хост: {host_str}\nПорт {pname} перешёл в DOWN',
                                    dedup_key=f'real_port_down:{nid}:{pname}',
                                    cooldown_sec=120,
                                )
                if res.get('online'):
                    cpu_thr = int(al.get('cpuThreshold') or 0)
                    if cpu_thr > 0 and isinstance(res.get('cpuLoad'), (int, float)) and res['cpuLoad'] >= cpu_thr:
                        self.notifier.emit(
                            'node_error',
                            f'Высокий CPU ({res["cpuLoad"]}%) на {n["name"]}',
                            f'Хост: {host_str}\nПорог: {cpu_thr}%',
                            dedup_key=f'real_cpu:{nid}',
                            cooldown_sec=300,
                        )
                    temp_thr = int(al.get('tempThreshold') or 0)
                    if temp_thr > 0 and res.get('temperature') is not None:
                        try:
                            tval = float(str(res['temperature']).replace('C', '').strip())
                        except ValueError:
                            tval = 0.0
                        if tval >= temp_thr:
                            self.notifier.emit(
                                'node_error',
                                f'Высокая температура ({tval}°C) на {n["name"]}',
                                f'Хост: {host_str}\nПорог: {temp_thr}°C',
                                dedup_key=f'real_temp:{nid}',
                                cooldown_sec=300,
                            )
        return self.snapshot(monitoring=monitoring)

    def run_cli(self, slot, cmd, *, read_only=False):
        cmd_s = str(cmd or '').strip()
        if not cmd_s:
            raise AuthError('Введите команду')
        if read_only and cmd_s not in READ_ONLY_DIAGNOSTICS:
            raise AuthError('Для этой роли разрешены только команды диагностики из списка', 403)
        with self.lock:
            node = next((n for n in self.graph['nodes'] if n['id'] == slot), None)
            if not node:
                raise AuthError('Устройство не найдено', 404)
            acc = node.get('realAccess')
            if not acc or not acc.get('host'):
                raise AuthError('Не задан IP-адрес устройства')
            proto = acc.get('protocol', 'tcp-ping')
            if proto not in ('mikrotik-api', 'mikrotik-rest', 'mikrotik-ssh'):
                raise AuthError('CLI-диагностика доступна для MikroTik API, REST или SSH')
            acc_copy = dict(acc)
        if read_only:
            rest_path, ssh_command = READ_ONLY_DIAGNOSTICS[cmd_s]
            if proto == 'mikrotik-ssh':
                return self._mikrotik_ssh(acc_copy, ssh_command)
            if proto == 'mikrotik-rest':
                res = self._mikrotik_rest(acc_copy, rest_path)
                return json.dumps(res, ensure_ascii=False, indent=2)[:12000]
        if proto == 'mikrotik-ssh':
            return self._mikrotik_ssh(acc_copy, cmd_s)
        parts = cmd_s.split()
        api_path = '/' + '/'.join(p for p in parts[0].strip('/').split('/') if p)
        if proto == 'mikrotik-api':
            (rows,) = self._ros_api_exec(acc_copy, [[api_path] + parts[1:]])
            if not rows:
                return '(пусто)'
            return '\n'.join('  '.join(f'{k}={v}' for k, v in r.items()) for r in rows[:80])
        rest_path = api_path.lstrip('/')
        if rest_path.endswith('/print'):
            rest_path = rest_path[:-6]
        res = self._mikrotik_rest(acc_copy, rest_path)
        return json.dumps(res, ensure_ascii=False, indent=2)[:12000]

    def add_neighbor_node(self, src_slot, nb):
        new_slot_to_poll = None
        with self.lock:
            src = next((n for n in self.graph['nodes'] if n['id'] == src_slot), None)
            if not src:
                raise AuthError('Исходное устройство не найдено', 404)
            addr = str(nb.get('address') or '').strip()
            mac = str(nb.get('mac') or '').strip().upper()
            ident = str(nb.get('identity') or addr or 'NEIGHBOR').strip()[:32]
            board = str(nb.get('board') or '')
            platform = str(nb.get('platform') or '')
            sys_descr = str(nb.get('sysDescr') or '')
            caps = str(nb.get('caps') or '')
            local_if = extract_phys_port(nb.get('localPhysPort') or nb.get('interface') or '')
            remote_if = extract_phys_port(nb.get('remotePhysPort') or nb.get('interfaceName') or '')

            kind, model_id, ports, pnames, _role, vendor = match_device_model(
                board=board, platform=platform, sys_descr=sys_descr, mac=mac, caps=caps, remote_if=remote_if,
            )
            existing = find_matching_node(self.graph, self.live, address=addr, mac=mac, identity=ident)
            if not existing:
                src_acc = src.get('realAccess') or {}
                new_acc = None
                if addr and HOST_RE.fullmatch(addr):
                    use_mt = vendor == 'mikrotik'
                    def_comm = src_acc.get('snmpCommunity') or 'public'
                    snmp_ok = False
                    if not use_mt:
                        try:
                            snmp_ok = bool(snmp_v2_get(addr, 161, def_comm, ['1.3.6.1.2.1.1.2.0'], timeout=0.7))
                        except Exception:
                            snmp_ok = False
                    new_acc = {
                        'protocol': src_acc.get('protocol', 'mikrotik-api') if use_mt else ('snmp-v2c' if snmp_ok else 'tcp-ping'),
                        'host': addr,
                        'port': src_acc.get('port', 8728) if use_mt else (161 if snmp_ok else 80),
                        'useHttps': bool(src_acc.get('useHttps', False)) if use_mt else False,
                        'username': src_acc.get('username', 'admin'),
                        'password': src_acc.get('password', '') if use_mt else '',
                        'snmpCommunity': def_comm,
                        'pollEnabled': True,
                    }
                slot = int(self.graph.get('next_id', 1))
                while any(n['id'] == slot for n in self.graph['nodes']):
                    slot += 1
                existing = {
                    'id': slot,
                    'name': ident,
                    'kind': kind,
                    'ports': ports,
                    'portNames': pnames,
                    'x': min(16000, int(src.get('x', 200)) + 320),
                    'y': min(16000, int(src.get('y', 200)) + (len(self.graph['nodes']) % 5) * 115),
                }
                if model_id:
                    existing['model'] = model_id
                if mac:
                    existing['mac'] = mac
                if new_acc:
                    existing['realAccess'] = new_acc
                    new_slot_to_poll = slot
                self.graph['nodes'].append(existing)
                self.graph['next_id'] = slot + 1
            else:
                if model_id and not existing.get('model'):
                    existing['model'] = model_id
                    existing['kind'] = kind
                    sync_named_ports(existing, pnames.values(), linked_ports(self.graph, existing['id']))
                if mac and not existing.get('mac'):
                    existing['mac'] = mac

            connect_exact_ports(self.graph, src, existing, local_if, remote_if)
            self._save_locked()
        if new_slot_to_poll is not None:
            self.poll_now(new_slot_to_poll)
            with self.lock:
                nd = next((n for n in self.graph['nodes'] if n['id'] == new_slot_to_poll), None)
                mon = self.live.get(new_slot_to_poll)
                if nd and mon and mon.get('online') and mon.get('ports') and not nd.get('model'):
                    if sync_node_ports_from_live_ifaces(nd, mon['ports'], linked_ports(self.graph, new_slot_to_poll)):
                        self._save_locked()
        return self.snapshot()

    def discover_neighbors(self, slot):
        with self.lock:
            node = next((n for n in self.graph['nodes'] if n['id'] == slot), None)
            if not node:
                raise AuthError('Устройство не найдено', 404)
            acc = node.get('realAccess')
            if not acc or acc.get('protocol') not in ('mikrotik-rest', 'mikrotik-api') or not acc.get('host'):
                raise AuthError('Обнаружение соседей (LLDP/MNDP) доступно по протоколу MikroTik API (8728) или REST API')
            acc_copy = dict(acc)
        if acc_copy.get('protocol') == 'mikrotik-api':
            (raw,) = self._ros_api_exec(acc_copy, [['/ip/neighbor/print']])
        else:
            raw = self._mikrotik_rest(acc_copy, 'ip/neighbor')
        if not isinstance(raw, list):
            return []
        return [
            {
                'identity': item.get('identity', ''),
                'address': item.get('address4') or item.get('address', ''),
                'interface': item.get('interface', ''),
                'localPhysPort': extract_phys_port(item.get('interface', '')),
                'interfaceName': item.get('interface-name', ''),
                'remotePhysPort': extract_phys_port(item.get('interface-name', '')),
                'platform': item.get('platform', ''),
                'board': item.get('board', ''),
                'sysDescr': item.get('system-description', ''),
                'caps': item.get('system-caps-enabled') or item.get('system-caps', ''),
                'mac': item.get('mac-address', ''),
            }
            for item in raw
        ]

    def scan_network(self, options=None):
        return scan_real_network(self, options)

    def apply_discovered(self, items):
        return apply_discovered_topology(self, items)

    def inspect_snmp_deep(self, slot=None, host=None, community=None, port=161, custom_oid=None):
        """Deep SNMP v2c analysis of a real device (system, vendor MIBs, UniFi Wi-Fi, VLANs, interfaces, LLDP, custom OID)."""
        target_host = (host or '').strip()
        target_comm = (community or '').strip()
        target_port = int(port or 161)
        node_name = ''
        if slot is not None:
            with self.lock:
                nd = next((n for n in self.graph['nodes'] if n['id'] == int(slot)), None)
                if not nd:
                    raise AuthError('Устройство не найдено в Реальной сети', 404)
                node_name = nd['name']
                acc = nd.get('realAccess') or {}
                configured_host = (acc.get('host') or '').strip()
                if target_host and target_host != configured_host:
                    raise AuthError('IP не совпадает с адресом выбранного устройства')
                target_host = configured_host
                target_comm = target_comm or (acc.get('snmpCommunity') or 'public')
                if acc.get('protocol') == 'snmp-v2c' and acc.get('port'):
                    target_port = int(acc['port'])
        if not target_host:
            raise AuthError('Укажите slot или IP-адрес (host) для SNMP-анализа')
        target_comm = target_comm or 'public'

        if custom_oid:
            clean_oid = str(custom_oid).strip().strip('.')
            walked = snmp_v2_walk(target_host, target_port, target_comm, clean_oid, max_rows=80, timeout=1.5)
            if not walked:
                walked = snmp_v2_get(target_host, target_port, target_comm, [clean_oid], timeout=1.5)
            return {'host': target_host, 'node': node_name, 'oid': clean_oid, 'results': walked}

        fake_node = {
            'id': int(slot or 0),
            'name': node_name or target_host,
            'realAccess': {'protocol': 'snmp-v2c', 'host': target_host, 'port': target_port, 'snmpCommunity': target_comm},
        }
        probe = self._probe_device(fake_node)
        sys_walk = snmp_v2_walk(target_host, target_port, target_comm, '1.3.6.1.2.1.1', max_rows=12, timeout=1.2)
        sys_oid = str(sys_walk.get('2.0') or probe.get('sysObjectId') or '')
        sys_descr = str(sys_walk.get('1.0') or probe.get('boardName') or '')
        sys_name = str(sys_walk.get('5.0') or '')
        enterprise_map = {
            '1.3.6.1.4.1.41112': 'Ubiquiti UniFi',
            '1.3.6.1.4.1.14988': 'MikroTik RouterOS',
            '1.3.6.1.4.1.35265': 'Eltex',
            '1.3.6.1.4.1.11863': 'TP-Link Omada / JetStream',
            '1.3.6.1.4.1.9': 'Cisco',
            '1.3.6.1.4.1.8072': 'Linux / Net-SNMP',
        }
        vendor_label = next((lbl for pref, lbl in enterprise_map.items() if sys_oid.startswith(pref)), 'Unknown / Generic')
        kind, rec_model, _, _, rec_role, _ = match_device_model(sys_descr=sys_descr, platform=vendor_label)
        lldp_rem = snmp_v2_walk(target_host, target_port, target_comm, '1.0.8802.1.1.2.1.4.1.1.9', max_rows=20, timeout=0.9)
        return {
            'host': target_host,
            'node': node_name or sys_name or target_host,
            'online': probe.get('online', False),
            'error': probe.get('error'),
            'sysName': sys_name,
            'sysDescr': sys_descr,
            'sysObjectId': sys_oid,
            'vendor': vendor_label,
            'inferredRole': rec_role,
            'recommendedKind': kind,
            'recommendedModel': rec_model,
            'uptime': probe.get('uptime'),
            'cpuLoad': probe.get('cpuLoad'),
            'vlans': probe.get('vlans', []),
            'wifi': probe.get('wifi'),
            'lldpNeighbors': list(lldp_rem.values()) if lldp_rem else [],
            'interfaces': probe.get('ports', {}),
        }

    def _poll_loop(self):
        while not self._stop.wait(20):
            try:
                self.poll_now(automatic=True)
            except Exception:
                pass
