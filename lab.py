#!/usr/bin/env python3
"""Local web editor and QEMU runner for the MikroTik CHR lab."""

import argparse
import errno
import base64
import binascii
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import difflib
import fcntl
import ipaddress
import json
import mimetypes
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import socket
import sqlite3
import ssl
import subprocess
import tempfile
import threading
import time
import unicodedata
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile
import io

from archive_store import (MAX_ARCHIVE, MAX_GRAPH, RESTORE, ArchiveError, configuration_name, create_archive, describe,
                           read_json as archive_json, recover_restore, stage_archive, sync_directory)
from ai_agent import AiAssistant
from auditor import apply_vlan_fix, run_failover_test, run_network_audit
from auth_notify import AuthError, AuthManager, NotificationManager, ROLE_LABELS
from capsman import apply_wifi_action, get_wifi_state
import hmac
import http.cookies
from design_catalog import DESIGN_MODELS
from design_engine import (
    build_design_bom,
    generate_node_cli,
    resolve_model_profile,
    run_design_audit,
    validate_design_link_fields,
    validate_design_node_fields,
)
from fabric import PC_NETWORK, Fabric, TestPc
from gateway_bridge import GatewayBridge
from images import IMAGE_ID_RE, ImageError, ImageManager, detect_disk_format
from lab_store import LabStore, legacy_json
from mcp_server import McpServer, run_password_ssh
from models_catalog import MIKROTIK_MODELS, VENDOR_MODELS
import queue
from rsc_adapt import adapt_export_for_hardware
from serial_console import SerialSession
from routeros import RouterConsole, portable_export, qmp
from urllib.parse import parse_qs, unquote, urlsplit
from workspaces_share import WorkspaceShareManager


ASSET = Path(__file__).resolve().parent
NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,20}')
MAX_DEVICES = 64
MAX_SLOTS = 254
MAX_COORD = 16384
MAX_PORTS = 54
PORT_NAME_RE = re.compile(r'^[A-Za-z0-9._/+ -]{1,32}$')
VALID_RAM = (128, 256, 512, 1024, 2048, 4096)
VALID_CPUS = (1, 2, 4)
MAX_SCRIPT = 65536
MAX_JSON = 32768
# A single byte can take six JSON bytes (for example, an escaped newline).
MAX_SETTINGS_JSON = MAX_JSON + 6 * MAX_SCRIPT
MAX_COMMENT = 500
KINDS = ('router', 'switch', 'nat', 'pc', 'qemu', 'device')
SINGLE_PORT = ('nat',)
STARTABLE = ('router', 'pc', 'qemu')
FOLDER_NAME = re.compile(r'[\w][\w .-]{0,59}')
MAX_FOLDER_DEPTH = 8
SERVICES_VERSION = 2
RUNTIME_ERRORS = (OSError, ValueError, RuntimeError, sqlite3.Error, subprocess.SubprocessError)


class RequestError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


@dataclass
class RouterRun:
    kind: str = 'router'
    status: str = 'queued'
    phase: str = ''
    process: subprocess.Popen | None = None
    cancelled: threading.Event = field(default_factory=threading.Event)
    error: str = ''
    management_error: str = ''
    script_error: str = ''
    ports_ready: set = field(default_factory=set)
    webfig_disabled: bool = False
    console: SerialSession | None = None
    pc: TestPc | None = None
    last_probe: float = 0.0


def write_json(path, data):
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as out:
        temporary = Path(out.name)
        try:
            json.dump(data, out, ensure_ascii=False, indent=2)
            out.write('\n')
            out.flush()
            os.fsync(out.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def normalize_ports(node):
    if type(node.get('ports')) is int:
        count = node['ports']
        node['ports'] = list(range(1, count + 1))
        node['management'] = count + 1


def valid_ports(ports):
    return (isinstance(ports, list) and 1 <= len(ports) <= MAX_PORTS
            and all(type(port) is int and 1 <= port <= MAX_PORTS for port in ports)
            and len(set(ports)) == len(ports))


def router_resources(node):
    model_id = node.get('model') or 'CHR'
    model = MIKROTIK_MODELS.get(model_id) or VENDOR_MODELS.get(model_id) or {}
    ram = int(node.get('ram') or model.get('defaultRam', 256))
    cpus = int(node.get('cpus') or model.get('defaultCpus', 1))
    return (max(ram, 512), max(cpus, 2)) if len(node['ports']) > 27 else (ram, cpus)


def validate_script(script):
    if not isinstance(script, str):
        raise RequestError('Скрипт должен быть текстом RouterOS')
    script = script.replace('\r\n', '\n').replace('\r', '\n')
    try:
        valid = len(script.encode('utf-8')) <= MAX_SCRIPT
    except UnicodeError:
        valid = False
    if not valid or any(ord(char) < 32 and char not in '\n\t' for char in script):
        raise RequestError('Скрипт должен занимать до 64 КиБ текста')
    return script


def validate_comment(comment):
    if not isinstance(comment, str):
        raise RequestError('Комментарий должен быть текстом')
    comment = comment.replace('\r\n', '\n').replace('\r', '\n').strip()
    if len(comment) > MAX_COMMENT or any(
        char not in '\n\t' and unicodedata.category(char) in ('Cc', 'Cs') for char in comment
    ):
        raise RequestError(f'Введите комментарий длиной до {MAX_COMMENT} символов')
    return comment


def pc_network(data):
    if not isinstance(data, dict) or data.get('mode') not in ('dhcp', 'static'):
        raise RequestError('Выберите DHCP или статический IPv4.')
    if data['mode'] == 'dhcp':
        return PC_NETWORK.copy()
    try:
        address = data.get('address')
        if not isinstance(address, str) or not re.fullmatch(r'[0-9.]+/[0-9]{1,2}', address):
            raise ValueError()
        interface = ipaddress.IPv4Interface(address)
        settings = {'mode': 'static', 'address': str(interface)}
        if interface.ip.is_unspecified or interface.ip.is_multicast or interface.ip.is_loopback:
            raise ValueError()
        for key in ('gateway', 'dns'):
            value = data.get(key, '')
            if not isinstance(value, str):
                raise ValueError()
            if value:
                ip = ipaddress.IPv4Address(value)
                if (ip.is_unspecified or ip.is_multicast or ip.is_loopback or
                        key == 'gateway' and (ip not in interface.network or ip == interface.ip)):
                    raise ValueError()
                settings[key] = str(ip)
    except ValueError as exc:
        raise RequestError('Укажите IPv4 в формате адрес/префикс, шлюз из этой подсети и IPv4 DNS.') from exc
    return settings


def archive_graph(data):
    if not isinstance(data, dict):
        raise ArchiveError('В архиве отсутствует схема')
    source_nodes, source_links, next_id = (data.get(key) for key in ('nodes', 'links', 'next_id'))
    if (not isinstance(source_nodes, list) or len(source_nodes) > MAX_DEVICES
            or not isinstance(source_links, list) or len(source_links) > MAX_DEVICES * MAX_PORTS // 2
            or type(next_id) is not int or not 1 <= next_id <= MAX_SLOTS + 1):
        raise ArchiveError('Некорректная схема стенда')
    nodes, names = {}, set()
    for source in source_nodes:
        if not isinstance(source, dict):
            raise ArchiveError('Некорректное устройство в архиве')
        slot, name, kind = source.get('id'), source.get('name'), source.get('kind', 'router')
        if (type(slot) is not int or not 1 <= slot < next_id or slot in nodes or kind not in KINDS
                or not isinstance(name, str) or not NAME.fullmatch(name) or name.lower() in names):
            raise ArchiveError('Некорректный тип, имя или номер устройства в архиве')
        raw_ports = source.get('ports')
        if type(raw_ports) is int and (kind != 'router' or not 1 <= raw_ports <= MAX_PORTS):
            raise ArchiveError('Некорректные порты в архиве')
        normalize_ports(source)
        ports, x, y = source.get('ports'), source.get('x'), source.get('y')
        if (not valid_ports(ports) or kind in SINGLE_PORT and ports != [1]
                or any(type(value) is not int or not 0 <= value <= MAX_COORD for value in (x, y))):
            raise ArchiveError('Некорректные порты или координаты устройства в архиве')
        node = {'id': slot, 'name': name, 'kind': kind, 'ports': sorted(ports), 'x': x, 'y': y}
        if 'comment' in source:
            node['comment'] = validate_comment(source['comment'])
        if 'model' in source and (source['model'] in MIKROTIK_MODELS or source['model'] in VENDOR_MODELS or source['model'] in DESIGN_MODELS):
            node['model'] = source['model']
        try:
            design_fields = validate_design_node_fields(source, node['ports'])
        except ValueError as exc:
            raise ArchiveError(str(exc)) from exc
        for dk, dv in design_fields.items():
            if dv is not None:
                node[dk] = dv
        if kind == 'qemu':
            if 'image' in source and source['image'] is not None:
                image = source['image']
                if isinstance(image, str) and IMAGE_ID_RE.fullmatch(image):
                    node['image'] = image
            if source.get('nicDriver') in ('virtio-net-pci', 'e1000'):
                node['nicDriver'] = source['nicDriver']
            if type(source.get('management')) is int and 2 <= source['management'] <= MAX_PORTS + 1:
                node['management'] = source['management']
        if source.get('ram') in VALID_RAM:
            node['ram'] = source['ram']
        if source.get('cpus') in VALID_CPUS:
            node['cpus'] = source['cpus']
        if 'portNames' in source and isinstance(source['portNames'], dict):
            pn = {str(k): str(v) for k, v in source['portNames'].items()
                  if str(k).isdigit() and int(k) in node['ports'] and PORT_NAME_RE.fullmatch(str(v))}
            if pn:
                node['portNames'] = pn
        if kind == 'router':
            management = source.get('management')
            if type(management) is not int or not 2 <= management <= MAX_PORTS + 1:
                raise ArchiveError('В архиве отсутствует порт управления CHR')
            node['management'] = management
            if 'script' in source:
                node['script'] = validate_script(source['script'])
            if 'config' in source:
                config = source['config']
                if (not isinstance(config, str) or not re.fullmatch(r'[A-Za-z0-9_-]+\.rsc', config)
                        or not (ASSET / 'configs' / config).is_file()):
                    raise ArchiveError('Архив ссылается на отсутствующий шаблон RouterOS')
                node['config'] = config
            if 'role' in source:
                role = source['role']
                if not isinstance(role, str) or not re.fullmatch(r'[\w .-]{0,40}', role):
                    raise ArchiveError('Некорректная роль CHR в архиве')
                node['role'] = role
            if 'image' in source and source['image'] is not None:
                image = source['image']
                if not isinstance(image, str) or not IMAGE_ID_RE.fullmatch(image):
                    raise ArchiveError('Некорректный идентификатор прошивки CHR в архиве')
                node['image'] = image
        if 'groupId' in source and source['groupId'] is not None:
            gid = source['groupId']
            if isinstance(gid, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,32}', gid):
                node['groupId'] = gid
        if kind == 'pc':
            node['network'] = pc_network(source.get('network', PC_NETWORK))
        nodes[slot] = node
        names.add(name.lower())
    links, identifiers, occupied = [], set(), set()
    for link in source_links:
        if not isinstance(link, dict):
            raise ArchiveError('Некорректный кабель в архиве')
        identifier, first, second = (link.get(key) for key in ('id', 'a', 'b'))
        if (not isinstance(identifier, str) or not re.fullmatch(r'[A-Za-z0-9-]{1,48}', identifier)
                or identifier in identifiers):
            raise ArchiveError('Некорректный номер кабеля в архиве')
        for endpoint in (first, second):
            if not isinstance(endpoint, list) or len(endpoint) != 2 or any(type(item) is not int for item in endpoint):
                raise ArchiveError('В архиве указан некорректный конец кабеля')
            slot, port = endpoint
            if slot not in nodes or port not in nodes[slot]['ports'] or tuple(endpoint) in occupied:
                raise ArchiveError('В архиве кабель занимает несуществующий или занятый порт')
            occupied.add(tuple(endpoint))
        if first[0] == second[0]:
            raise ArchiveError('В архиве кабель соединяет порты одного устройства')
        identifiers.add(identifier)
        item = {'id': identifier, 'a': first, 'b': second}
        if link.get('disabled') is True:
            item['disabled'] = True
        if type(link.get('delayMs')) is int and 0 < link['delayMs'] <= 5000:
            item['delayMs'] = link['delayMs']
        if type(link.get('jitterMs')) is int and 0 < link['jitterMs'] <= 2000:
            item['jitterMs'] = link['jitterMs']
        if isinstance(link.get('lossPct'), (int, float)) and 0 < link['lossPct'] <= 100:
            item['lossPct'] = float(link['lossPct'])
        try:
            link_design = validate_design_link_fields(link)
        except ValueError as exc:
            raise ArchiveError(str(exc)) from exc
        for lk, lv in link_design.items():
            if lv is not None and lv != 'auto':
                item[lk] = lv
        links.append(item)
    groups, group_ids = [], set()
    raw_groups = data.get('groups', [])
    if not isinstance(raw_groups, list) or len(raw_groups) > MAX_DEVICES:
        raise ArchiveError('Некорректный список подкарт в архиве')
    for grp in raw_groups:
        if not isinstance(grp, dict):
            raise ArchiveError('Некорректная подкарта в архиве')
        gid, gname = grp.get('id'), grp.get('name')
        gx, gy = grp.get('x', 0), grp.get('y', 0)
        if (not isinstance(gid, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,32}', gid) or gid in group_ids
                or not isinstance(gname, str) or not gname.strip() or len(gname) > 48
                or any(type(v) is not int or not 0 <= v <= MAX_COORD for v in (gx, gy))):
            raise ArchiveError('Некорректные данные подкарты в архиве')
        item = {
            'id': gid, 'name': gname.strip(),
            'comment': validate_comment(grp.get('comment', '')),
            'x': gx, 'y': gy,
        }
        if grp.get('parentGroupId') is not None:
            pg = grp['parentGroupId']
            if not isinstance(pg, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,32}', pg):
                raise ArchiveError('Некорректный parentGroupId в архиве')
            item['parentGroupId'] = pg
        if grp.get('expanded') is True:
            item['expanded'] = True
        if type(grp.get('rackUnits')) is int and 12 <= grp['rackUnits'] <= 52:
            item['rackUnits'] = grp['rackUnits']
        if grp.get('kind') in ('submap', 'rack', 'building'):
            item['kind'] = grp['kind']
        group_ids.add(gid)
        groups.append(item)
    for node in nodes.values():
        if 'groupId' in node and node['groupId'] not in group_ids:
            node.pop('groupId', None)
    notes, note_ids = [], set()
    raw_notes = data.get('notes', [])
    if isinstance(raw_notes, list) and len(raw_notes) <= MAX_DEVICES:
        for note in raw_notes:
            if not isinstance(note, dict):
                continue
            nid = note.get('id')
            nx, ny = note.get('x', 0), note.get('y', 0)
            ntext = note.get('text', '')
            if (isinstance(nid, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,32}', nid) and nid not in note_ids
                    and isinstance(ntext, str) and ntext.strip() and len(ntext) <= 400
                    and all(type(v) is int and 0 <= v <= MAX_COORD for v in (nx, ny))):
                nitem = {'id': nid, 'text': ntext.strip(), 'x': nx, 'y': ny}
                if note.get('color') in ('yellow', 'blue', 'green', 'pink'):
                    nitem['color'] = note['color']
                note_ids.add(nid)
                notes.append(nitem)
    out = {'nodes': list(nodes.values()), 'links': links, 'groups': groups, 'notes': notes, 'next_id': next_id}
    if data.get('uiMode') in ('lab', 'design'):
        out['uiMode'] = data['uiMode']
    return out


class Lab:
    def __init__(self, state, bind, image):
        self.state = state
        self.bind = bind
        self.requested_image = image
        self.image = None
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.runtime = state / 'run'
        if len(os.fsencode(self.runtime / '254.serial')) > 107 or ',' in str(state):
            raise RuntimeError('Choose a shorter --state path without commas')
        self.instance = (state / 'lock').open('w')
        try:
            fcntl.flock(self.instance, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError('This lab state is already open by another server') from exc

        self.store = LabStore(state)
        recover_restore(state, self.store.get('restore_id'))
        self.runtime.mkdir(mode=0o700, exist_ok=True)
        self.catalog = state / 'configurations'
        self.catalog.mkdir(mode=0o700, exist_ok=True)
        self.catalog_lock = threading.Lock()
        self.lock = threading.RLock()
        self.image_lock = threading.Lock()
        self.images = ImageManager(state, image, store=self.store)
        self.gateway = GatewayBridge(ASSET, state, store=self.store)
        self.notifier = NotificationManager(self.store)
        self.auth = AuthManager(self.store, notifier=self.notifier)
        self.ws = WorkspaceShareManager(self.store, notifier=self.notifier)
        self.mcp = McpServer(self)
        self.ai = AiAssistant(self.store, self)
        self.runs = {}
        self.children = set()
        self.carriers = {}
        preset = self.store.get('web', {}).get('preset', 'empty')

        def initial_topology():
            legacy = legacy_json(state / 'topology.json', None)
            if legacy is not None:
                return legacy
            if preset == 'enterprise':
                seed = ASSET / 'examples/enterprise-21-topology.json'
                return archive_graph(json.loads(seed.read_text(encoding='utf-8')))
            return json.loads((ASSET / 'topology.json').read_text(encoding='utf-8'))

        self.graph = self.store.seed('topology', initial_topology)
        self.graph.setdefault('groups', [])
        for node in self.graph['nodes']:
            normalize_ports(node)
        self.stop_orphans()
        self.fabric = Fabric()
        self.patch_fabric()
        self.gateway.start()
        self.work = ThreadPoolExecutor(max_workers=4)
        self.wake_carrier = threading.Event()
        self.closing = threading.Event()
        self.carrier = threading.Thread(target=self.refresh_carriers, daemon=True)
        self.carrier.start()
        self.probes = ThreadPoolExecutor(max_workers=8)
        self.monitor = threading.Thread(target=self.monitor_management, daemon=True)
        self.monitor.start()

    def stop_orphans(self):
        for path in self.runtime.glob('*.qmp'):
            try:
                # A surviving emulator can reconnect to neither the new fabric nor its old listeners.
                qmp(path, 'quit')
            except RUNTIME_ERRORS:
                pass

    def patch_fabric(self):
        links = [(tuple(link['a']), tuple(link['b'])) for link in self.graph['links'] if not link.get('disabled')]
        link_meta = {
            link['id']: {
                'a': tuple(link['a']),
                'b': tuple(link['b']),
                'delayMs': link.get('delayMs', 0),
                'jitterMs': link.get('jitterMs', 0),
                'lossPct': link.get('lossPct', 0.0),
            }
            for link in self.graph['links'] if not link.get('disabled')
        }
        switches = {}
        switch_port_plans = {}
        for node in self.graph['nodes']:
            kind = node.get('kind')
            if kind == 'switch':
                switches[node['id']] = node['ports']
            elif kind == 'device':
                role = (resolve_model_profile(node).get('hardware') or {}).get('role')
                if role in ('switch', 'patch-panel'):
                    switches[node['id']] = node['ports']
                    for p_str, p_entry in (node.get('portPlan') or {}).items():
                        if str(p_str).isdigit():
                            switch_port_plans[(node['id'], int(p_str))] = p_entry
        clouds = {node['id']: self.path(node['id'], 'qmp') for node in self.graph['nodes'] if node.get('kind') == 'nat'}
        self.fabric.call(self.fabric.patch(links, switches, clouds, link_meta=link_meta, switch_port_plans=switch_port_plans))

    def set_ui_mode(self, mode):
        if mode not in ('lab', 'design'):
            raise RequestError('Режим должен быть lab или design')
        with self.lock:
            self.commit({**self.graph, 'uiMode': mode})

    def update_link_meta(self, link_id, data):
        with self.lock:
            links = self.graph['links']
            found = False
            new_links = []
            try:
                updates = validate_design_link_fields(data)
            except ValueError as exc:
                raise RequestError(str(exc)) from exc
            for link in links:
                if link['id'] == link_id:
                    found = True
                    updated = dict(link)
                    for k, v in updates.items():
                        if v is None or v == 'auto':
                            updated.pop(k, None)
                        else:
                            updated[k] = v
                    new_links.append(updated)
                else:
                    new_links.append(link)
            if not found:
                raise RequestError('Соединение не найдено', 404)
            self.commit({**self.graph, 'links': new_links})

    def update_link_state(self, link_id, data):
        with self.lock:
            links = self.graph['links']
            found = False
            new_links = []
            for link in links:
                if link['id'] == link_id:
                    found = True
                    updated = dict(link)
                    if 'disabled' in data:
                        if data['disabled']:
                            updated['disabled'] = True
                        else:
                            updated.pop('disabled', None)
                    if 'delayMs' in data:
                        val = data['delayMs']
                        if val is None or val == 0:
                            updated.pop('delayMs', None)
                        elif type(val) is int and 0 <= val <= 5000:
                            updated['delayMs'] = val
                        else:
                            raise RequestError('Задержка линка должна быть от 0 до 5000 мс')
                    if 'jitterMs' in data:
                        val = data['jitterMs']
                        if val is None or val == 0:
                            updated.pop('jitterMs', None)
                        elif type(val) is int and 0 <= val <= 2000:
                            updated['jitterMs'] = val
                        else:
                            raise RequestError('Джиттер должен быть от 0 до 2000 мс')
                    if 'lossPct' in data:
                        val = data['lossPct']
                        if val is None or val == 0:
                            updated.pop('lossPct', None)
                        elif isinstance(val, (int, float)) and not isinstance(val, bool) and 0 <= val <= 100:
                            updated['lossPct'] = round(float(val), 2)
                        else:
                            raise RequestError('Потери пакетов должны быть от 0 до 100%')
                    new_links.append(updated)
                else:
                    new_links.append(link)
            if not found:
                raise RequestError('Соединение не найдено', 404)
            self.commit({**self.graph, 'links': new_links})
            self.patch_fabric()
            self.wake_carrier.set()

    def set_link_disabled(self, link_id, disabled):
        self.update_link_state(link_id, {'disabled': bool(disabled)})

    def refresh_carriers(self):
        while not self.closing.is_set():
            self.wake_carrier.wait(timeout=1)
            self.wake_carrier.clear()
            with self.lock:
                for slot, run in self.runs.items():
                    if run.status == 'running' and run.process.poll() is not None:
                        run.status = 'stopping'
                        run.error = 'Процесс устройства завершился. Проверьте журнал в run/.'
                        threading.Thread(target=self.finish, args=(slot, run), daemon=True).start()
                slots = {
                    slot for slot, run in self.runs.items()
                    if run.process and run.process.poll() is None and not run.cancelled.is_set()
                }
                nat = self.fabric.call(self.fabric.nat_status())
                attached = slots | {node['id'] for node in self.graph['nodes'] if node.get('kind') in ('switch', 'device')}
                attached.update(slot for slot, status in nat.items() if status == 'running')
                wired = {
                    tuple(endpoint) for link in self.graph['links']
                    if not link.get('disabled') and link['a'][0] in attached and link['b'][0] in attached
                    for endpoint in (link['a'], link['b'])
                }
                desired = {
                    (node['id'], port): (node['id'], port) in wired
                    for node in self.graph['nodes'] if node['id'] in slots and node.get('kind', 'router') in ('router', 'qemu')
                    for port in node['ports']
                }
                for endpoint in self.carriers.keys() - desired.keys():
                    del self.carriers[endpoint]
                changes = [(endpoint, up, self.runs[endpoint[0]]) for endpoint, up in desired.items()
                           if self.carriers.get(endpoint) != up]

            for (slot, port), up, run in changes:
                if self.closing.is_set():
                    return
                try:
                    qmp(self.path(slot, 'qmp'), 'set_link', {'name': f'nic{port}', 'up': up})
                except RUNTIME_ERRORS:
                    continue
                with self.lock:
                    if self.runs.get(slot) is run and not run.cancelled.is_set():
                        self.carriers[(slot, port)] = up

    def path(self, slot, kind):
        return self.runtime / f'{slot}.{kind}'

    def commit(self, graph):
        self.store.set('topology', graph)
        self.graph = graph

    def lookup(self, slot):
        if type(slot) is int:
            for node in self.graph['nodes']:
                if node['id'] == slot:
                    return node
        raise RequestError('Устройство не найдено', 404)

    def lookup_selection(self, slots):
        if (not isinstance(slots, list) or not 1 <= len(slots) <= MAX_DEVICES
                or any(type(slot) is not int for slot in slots)):
            raise RequestError('Укажите выделенные устройства')
        return [self.lookup(slot) for slot in dict.fromkeys(slots)]

    def require_stopped(self):
        if self.children or any(run.status not in ('stopped', 'error') for run in self.runs.values()):
            raise RequestError('Остановите все CHR и тестовые ПК перед сохранением или загрузкой стенда', 409)

    def archive(self, destination, name):
        with self.lock:
            self.require_stopped()
            return create_archive(destination, self.graph, self.runtime, name)

    def configuration_folder(self, folder):
        if not isinstance(folder, str):
            raise RequestError('Выберите папку каталога')
        directory = self.catalog
        parts = folder.split('/') if folder else []
        if len(parts) > MAX_FOLDER_DEPTH:
            raise RequestError('Допустимо не более восьми уровней папок')
        for name in parts:
            if not FOLDER_NAME.fullmatch(name) or name != name.strip():
                raise RequestError('Некорректное имя папки')
            directory = directory / name
            if directory.is_symlink() or not directory.is_dir():
                raise RequestError('Папка не найдена', 404)
        return directory

    @staticmethod
    def folder_name(name):
        if not isinstance(name, str) or not FOLDER_NAME.fullmatch(name.strip()):
            raise RequestError('Имя папки должно содержать до 60 букв, цифр, пробелов, точек или дефисов')
        return name.strip()

    def create_configuration_folder(self, parent, name):
        name = self.folder_name(name)
        with self.catalog_lock:
            directory = self.configuration_folder(parent)
            if len(directory.relative_to(self.catalog).parts) >= MAX_FOLDER_DEPTH:
                raise RequestError('Допустимо не более восьми уровней папок')
            try:
                (directory / name).mkdir(mode=0o700)
            except FileExistsError as exc:
                raise RequestError('Папка с таким именем уже есть', 409) from exc
            sync_directory(directory)
        return {'folder': '/'.join(filter(None, (parent, name)))}

    def rename_configuration_folder(self, folder, name):
        if folder == '':
            raise RequestError('Корень каталога переименовать нельзя')
        name = self.folder_name(name)
        with self.catalog_lock:
            current = self.configuration_folder(folder)
            target = current.with_name(name)
            if target != current:
                if target.exists() or target.is_symlink():
                    raise RequestError('Папка с таким именем уже есть', 409)
                current.rename(target)
                sync_directory(target.parent)
        return {'folder': target.relative_to(self.catalog).as_posix()}

    def delete_configuration_folder(self, folder):
        if folder == '':
            raise RequestError('Корень каталога удалить нельзя')
        with self.catalog_lock:
            directory = self.configuration_folder(folder)
            try:
                directory.rmdir()
            except OSError as exc:
                if exc.errno in (errno.ENOTEMPTY, errno.EEXIST):
                    raise RequestError('Можно удалить только пустую папку', 409) from exc
                if exc.errno == errno.ENOENT:
                    raise RequestError('Папка не найдена', 404) from exc
                raise
            sync_directory(directory.parent)

    def configuration_path(self, identifier, folder=''):
        if not re.fullmatch(r'[0-9a-f]{24}', identifier):
            raise RequestError('Конфигурация не найдена', 404)
        path = self.configuration_folder(folder) / f'{identifier}.zip'
        if path.is_symlink():
            raise RequestError('Конфигурация не найдена', 404)
        return path

    def read_catalog_names(self):
        try:
            names = self.store.seed('catalog_names', lambda: legacy_json(self.catalog / '.names.json', {}))
        except FileNotFoundError:
            return {}
        except ValueError as exc:
            raise ArchiveError('Не удалось прочитать названия конфигураций') from exc
        if not isinstance(names, dict):
            raise ArchiveError('Не удалось прочитать названия конфигураций')
        return names

    def list_configurations(self):
        configurations, folders, empty_folders = [], [], []
        with self.catalog_lock:
            names = self.read_catalog_names()
            pending = [self.catalog]
            while pending:
                directory = pending.pop()
                relative = directory.relative_to(self.catalog)
                folder = relative.as_posix() if relative.parts else ''
                entries = list(directory.iterdir())
                if folder and not entries:
                    empty_folders.append(folder)
                for path in entries:
                    if path.is_symlink():
                        continue
                    if path.is_dir() and len(relative.parts) < MAX_FOLDER_DEPTH:
                        if FOLDER_NAME.fullmatch(path.name) and path.name == path.name.strip():
                            pending.append(path)
                            folders.append(path.relative_to(self.catalog).as_posix())
                    elif path.is_file() and re.fullmatch(r'[0-9a-f]{24}\.zip', path.name):
                        try:
                            with ZipFile(path) as archive:
                                entry = describe(archive)
                                entry['name'] = names.get(path.stem, entry['name'])
                                configurations.append({'id': path.stem, 'folder': folder, **entry})
                        except (BadZipFile, ValueError, KeyError, OSError):
                            continue
        configurations.sort(key=lambda entry: (entry['created'], entry['id']), reverse=True)
        return {'configurations': configurations, 'folders': sorted(folders, key=str.casefold),
                'emptyFolders': sorted(empty_folders, key=str.casefold)}

    def preview_configuration(self, identifier, folder):
        try:
            with self.catalog_lock:
                with ZipFile(self.configuration_path(identifier, folder)) as archive:
                    details = describe(archive)
                    details['name'] = self.read_catalog_names().get(identifier, details['name'])
                    graph = archive_graph(archive_json(archive, 'topology.json', MAX_GRAPH))
        except FileNotFoundError as exc:
            raise RequestError('Конфигурация не найдена', 404) from exc
        except (BadZipFile, ValueError, KeyError) as exc:
            raise ArchiveError('Не удалось прочитать схему сохранённой конфигурации') from exc
        nodes = [{key: value for key, value in node.items()
                  if key in ('id', 'name', 'kind', 'model', 'x', 'y', 'ports', 'portNames', 'role', 'comment')} for node in graph['nodes']]
        return {**details, 'nodes': nodes, 'links': graph['links']}

    def rename_configuration(self, identifier, folder, name):
        name = configuration_name(name)
        with self.catalog_lock:
            if not self.configuration_path(identifier, folder).is_file():
                raise RequestError('Конфигурация не найдена', 404)
            names = self.read_catalog_names()
            names[identifier] = name
            self.store.set('catalog_names', names)
            sync_directory(self.catalog)
        return {'id': identifier, 'folder': folder, 'name': name}

    def save_configuration(self, name, folder=''):
        identifier = secrets.token_hex(12)
        with self.catalog_lock:
            destination = self.configuration_path(identifier, folder)
            temporary = tempfile.NamedTemporaryFile(dir=destination.parent, prefix='.saving-', delete=False)
        with temporary as file:
            path = Path(file.name)
            try:
                info = self.archive(file, name)
                file.flush()
                os.fsync(file.fileno())
                with self.catalog_lock:
                    path.replace(destination)
                    sync_directory(destination.parent)
            finally:
                path.unlink(missing_ok=True)
        return {'id': identifier, 'folder': folder, **info}

    def load_configuration(self, identifier, folder=''):
        try:
            file = self.configuration_path(identifier, folder).open('rb')
        except FileNotFoundError as exc:
            raise RequestError('Конфигурация не найдена', 404) from exc
        with file:
            self.restore(file)

    def delete_configuration(self, identifier, folder=''):
        with self.catalog_lock:
            path = self.configuration_path(identifier, folder)
            try:
                names = self.read_catalog_names()
                path.unlink()
                sync_directory(path.parent)
                if identifier in names:
                    del names[identifier]
                    self.store.set('catalog_names', names)
                    sync_directory(self.catalog)
            except FileNotFoundError as exc:
                raise RequestError('Конфигурация не найдена', 404) from exc

    def move_configuration(self, identifier, folder, destination):
        with self.catalog_lock:
            current = self.configuration_path(identifier, folder)
            target = self.configuration_path(identifier, destination)
            if not current.is_file():
                raise RequestError('Конфигурация не найдена', 404)
            if current != target:
                if target.exists():
                    raise RequestError('В выбранной папке уже есть этот архив', 409)
                current.rename(target)
                sync_directory(target.parent)
                sync_directory(current.parent)
        return {'id': identifier, 'folder': destination}

    def restore(self, file):
        with self.lock:
            self.require_stopped()
        with tempfile.TemporaryDirectory(dir=self.state, prefix='.import-') as scratch:
            workspace = Path(scratch)
            graph = stage_archive(file, workspace, archive_graph)
            restore_id = secrets.token_hex(16)
            write_json(workspace / 'restore-id', restore_id)
            # Persist the marker before touching the current runtime directory.
            for path in (workspace / 'run').iterdir():
                with path.open('rb') as current:
                    os.fsync(current.fileno())
            sync_directory(workspace / 'run')
            sync_directory(workspace)
            with self.lock:
                self.require_stopped()
                transaction = self.state / RESTORE
                if transaction.exists():
                    raise RequestError('Предыдущая загрузка ещё не завершена', 409)
                previous = self.graph
                previous_restore_id = self.store.get('restore_id')
                workspace.rename(transaction)
                sync_directory(self.state)
                try:
                    self.fabric.call(self.fabric.patch([], {}, {}))
                    self.runtime.rename(transaction / 'previous-run')
                    sync_directory(transaction)
                    sync_directory(self.state)
                    (transaction / 'run').rename(self.runtime)
                    sync_directory(transaction)
                    sync_directory(self.state)
                    self.graph = graph
                    self.patch_fabric()
                    with self.store.transaction() as db:
                        self.store.write(db, 'topology', graph)
                        self.store.write(db, 'restore_id', restore_id)
                except Exception:
                    try:
                        self.fabric.call(self.fabric.patch([], {}, {}))
                    finally:
                        recover_restore(self.state, previous_restore_id)
                        self.graph = previous
                    self.patch_fabric()
                    raise
                self.runs.clear()
                self.carriers.clear()
                self.wake_carrier.set()
                recover_restore(self.state, restore_id)

    def coordinates(self, data):
        x, y = data.get('x'), data.get('y')
        if any(type(value) is not int or not 0 <= value <= MAX_COORD for value in (x, y)):
            raise RequestError('Координаты вне рабочей области')
        return x, y

    def device_name(self, name, slot=None):
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise RequestError('Имя должно содержать от 1 до 21 латинского символа, цифры, дефис или подчёркивание')
        if any(node['id'] != slot and node['name'].lower() == name.lower() for node in self.graph['nodes']):
            raise RequestError('Устройство с таким именем уже есть', 409)
        return name

    def add_node(self, data):
        with self.lock:
            x, y = self.coordinates(data)
            name, ports = self.device_name(data.get('name')), data.get('ports')
            kind = data.get('kind', 'router')
            if kind not in KINDS:
                raise RequestError('Выберите тип устройства')
            model_id = data.get('model')
            if kind == 'router':
                if model_id is not None:
                    if not isinstance(model_id, str) or model_id not in MIKROTIK_MODELS:
                        raise RequestError('Неизвестная модель MikroTik')
                else:
                    model_id = 'CHR'
                profile = MIKROTIK_MODELS[model_id]
                if model_id != 'CHR' and 'ports' not in data:
                    ports = profile['ports']
            if kind == 'qemu':
                model_id = model_id or 'generic-qcow2'
                if not isinstance(model_id, str) or model_id not in VENDOR_MODELS:
                    raise RequestError('Неизвестный профиль сторонней ОС QEMU')
                profile = VENDOR_MODELS[model_id]
                if 'ports' not in data:
                    ports = profile['ports']
            if kind == 'device':
                if not isinstance(model_id, str) or model_id not in DESIGN_MODELS:
                    raise RequestError('Неизвестная модель оборудования в каталоге')
                profile = DESIGN_MODELS[model_id]
                if 'ports' not in data:
                    ports = profile['ports']
            if type(ports) is not int or not 1 <= ports <= MAX_PORTS:
                raise RequestError(f'Выберите от 1 до {MAX_PORTS} портов')
            if kind == 'pc' and not 1 <= ports <= 4:
                raise RequestError('Выберите от 1 до 4 портов для тестового ПК')
            if kind in SINGLE_PORT and ports != 1:
                raise RequestError('У этого устройства один Ethernet-порт')
            nodes = self.graph['nodes']
            slot = self.graph['next_id']
            if len(nodes) >= MAX_DEVICES or slot > MAX_SLOTS:
                raise RequestError('Достигнут предел размера этого стенда')
            node = {'id': slot, 'name': name, 'kind': kind, 'ports': list(range(1, ports + 1)), 'x': x, 'y': y}
            if kind == 'router':
                node['model'] = model_id
                if model_id != 'CHR' and not data.get('portNames') and ports == profile['ports']:
                    node['portNames'] = dict(profile['portNames'])
                ram = data.get('ram')
                cpus = data.get('cpus')
                if ram in VALID_RAM:
                    node['ram'] = ram
                elif profile.get('defaultRam') and profile['defaultRam'] != 256:
                    node['ram'] = profile['defaultRam']
                if cpus in VALID_CPUS:
                    node['cpus'] = cpus
                elif profile.get('defaultCpus') and profile['defaultCpus'] != 1:
                    node['cpus'] = profile['defaultCpus']
            if 'comment' in data:
                node['comment'] = validate_comment(data['comment'])
            if isinstance(data.get('groupId'), str) and data['groupId']:
                gid = data['groupId']
                if not any(g['id'] == gid for g in self.graph.get('groups', [])):
                    raise RequestError('Указанная подкарта не найдена')
                node['groupId'] = gid
            if isinstance(data.get('portNames'), dict):
                pn = {str(k): str(v) for k, v in data['portNames'].items()
                      if str(k).isdigit() and int(k) in node['ports'] and PORT_NAME_RE.fullmatch(str(v))}
                if pn:
                    node['portNames'] = pn
            if kind == 'router':
                node['management'] = MAX_PORTS + 1
                requested_img = data.get('image')
                if isinstance(requested_img, str) and requested_img.strip():
                    img_id = requested_img.strip()
                    self.images.get_image_path(img_id)
                    node['image'] = img_id
                elif default_img := self.images.default_image_id():
                    node['image'] = default_img
                requested_cfg = data.get('config')
                if isinstance(requested_cfg, str) and requested_cfg.strip():
                    node['config'] = self.validate_config_name(requested_cfg.strip())
            if kind == 'qemu':
                node['model'] = model_id
                node['management'] = MAX_PORTS + 1
                if data.get('nicDriver') in ('virtio-net-pci', 'e1000'):
                    node['nicDriver'] = data['nicDriver']
                elif profile.get('nicDriver'):
                    node['nicDriver'] = profile['nicDriver']
                if not data.get('portNames') and ports == profile['ports']:
                    node['portNames'] = dict(profile['portNames'])
            if kind == 'device':
                node['model'] = model_id
                if not data.get('portNames') and ports == profile['ports']:
                    node['portNames'] = dict(profile['portNames'])
            try:
                design_fields = validate_design_node_fields(data, node['ports'])
            except ValueError as exc:
                raise RequestError(str(exc)) from exc
            for dk, dv in design_fields.items():
                if dv is not None:
                    node[dk] = dv
                node['ram'] = data['ram'] if data.get('ram') in VALID_RAM else profile.get('defaultRam', 512)
                node['cpus'] = data['cpus'] if data.get('cpus') in VALID_CPUS else profile.get('defaultCpus', 1)
                requested_img = data.get('image')
                if isinstance(requested_img, str) and requested_img.strip():
                    img_id = requested_img.strip()
                    self.images.get_image_path(img_id)
                    node['image'] = img_id
            if kind == 'pc':
                node['network'] = PC_NETWORK.copy()
            self.commit({**self.graph, 'nodes': [*nodes, node], 'next_id': slot + 1})
            if kind in ('switch', 'nat'):
                self.patch_fabric()
                self.wake_carrier.set()

    def move_node(self, slot, data):
        self.move_nodes([{**data, 'id': slot}])

    def move_nodes(self, positions):
        if not isinstance(positions, list) or not 1 <= len(positions) <= MAX_DEVICES:
            raise RequestError('Выберите устройства для перемещения')
        with self.lock:
            updated = {}
            for position in positions:
                if not isinstance(position, dict) or type(position.get('id')) is not int:
                    raise RequestError('Некорректный номер устройства')
                slot = position['id']
                self.lookup(slot)
                if slot in updated:
                    raise RequestError('Устройство указано несколько раз')
                x, y = self.coordinates(position)
                updated[slot] = {'x': x, 'y': y}
            nodes = [{**node, **updated[node['id']]} if node['id'] in updated else node
                     for node in self.graph['nodes']]
            self.commit({**self.graph, 'nodes': nodes})

    def edit_node(self, slot, data):
        with self.lock:
            node = self.lookup(slot)
            updated = node.copy()
            if 'name' in data:
                updated['name'] = self.device_name(data['name'], slot)
            if 'comment' in data:
                updated['comment'] = validate_comment(data['comment'])
            if 'model' in data:
                if node.get('kind', 'router') != 'router':
                    raise RequestError('Модель MikroTik доступна только для CHR')
                model_id = data['model']
                if not isinstance(model_id, str) or model_id not in MIKROTIK_MODELS:
                    raise RequestError('Неизвестная модель MikroTik')
                profile = MIKROTIK_MODELS[model_id]
                target_ports = list(range(1, profile['ports'] + 1)) if model_id != 'CHR' else updated['ports']
                target_names = dict(profile['portNames']) if model_id != 'CHR' else {}
                ports_or_names_differ = (
                    updated['ports'] != target_ports or updated.get('portNames', {}) != target_names
                )
                if ports_or_names_differ:
                    if self.status(slot) not in ('stopped', 'error'):
                        raise RequestError('Остановите роутер перед сменой модели', 409)
                    for link in self.graph['links']:
                        if any(end[0] == slot and end[1] not in target_ports for end in (link['a'], link['b'])):
                            raise RequestError('Сначала отключите кабель от удаляемого порта', 409)
                    updated['ports'] = target_ports
                    if target_names:
                        updated['portNames'] = target_names
                    else:
                        updated.pop('portNames', None)
                    if any(p >= updated.get('management', 0) for p in updated['ports']):
                        updated['management'] = MAX_PORTS + 1
                updated['model'] = model_id
            if 'ports' in data:
                if node.get('kind') in SINGLE_PORT:
                    raise RequestError('У этого устройства один Ethernet-порт')
                if self.status(slot) not in ('stopped', 'error'):
                    raise RequestError('Остановите роутер перед изменением портов', 409)
                ports = data['ports']
                if not valid_ports(ports):
                    raise RequestError(f'Выберите от 1 до {MAX_PORTS} разных портов ether1–ether{MAX_PORTS}')
                for link in self.graph['links']:
                    if any(end[0] == slot and end[1] not in ports for end in (link['a'], link['b'])):
                        raise RequestError('Сначала отключите кабель от удаляемого порта', 409)
                updated['ports'] = sorted(ports)
                if updated.get('kind', 'router') == 'router' and any(p >= updated.get('management', 0) for p in updated['ports']):
                    updated['management'] = MAX_PORTS + 1
            if 'portNames' in data:
                if isinstance(data['portNames'], dict):
                    pn = {str(k): str(v) for k, v in data['portNames'].items()
                          if str(k).isdigit() and int(k) in updated['ports'] and PORT_NAME_RE.fullmatch(str(v))}
                    if pn:
                        updated['portNames'] = pn
                    else:
                        updated.pop('portNames', None)
                elif data['portNames'] is None:
                    updated.pop('portNames', None)
            if 'script' in data:
                if node.get('kind', 'router') != 'router':
                    raise RequestError('Скрипт запуска доступен только для CHR')
                updated['script'] = validate_script(data['script'])
            if 'image' in data:
                if node.get('kind', 'router') not in ('router', 'qemu'):
                    raise RequestError('Выбор образа доступен только для CHR и QEMU')
                if self.status(slot) not in ('stopped', 'error'):
                    raise RequestError('Остановите устройство перед сменой образа', 409)
                img_id = data['image']
                if img_id:
                    self.images.get_image_path(img_id)
                if img_id != node.get('image'):
                    overlay = self.path(slot, 'qcow2')
                    if overlay.exists() and data.get('recreateDisk') is not True:
                        raise RequestError('У этого устройства уже создан диск. Подтвердите пересоздание диска для смены образа.', 409)
                    for ext in ('pending.qcow2', 'qcow2', 'ready', 'ready.tmp', 'hardware.json'):
                        self.path(slot, ext).unlink(missing_ok=True)
                    if img_id:
                        updated['image'] = img_id
                    else:
                        updated.pop('image', None)
            if 'config' in data:
                if node.get('kind', 'router') != 'router':
                    raise RequestError('Шаблон .rsc доступен только для CHR')
                if self.status(slot) not in ('stopped', 'error'):
                    raise RequestError('Остановите роутер перед сменой шаблона .rsc', 409)
                cfg = data['config']
                if cfg:
                    updated['config'] = self.validate_config_name(cfg)
                else:
                    updated.pop('config', None)
            if 'network' in data:
                if node.get('kind') != 'pc':
                    raise RequestError('Настройки IPv4 доступны только для тестового ПК')
                if self.status(slot) not in ('stopped', 'error'):
                    raise RequestError('Остановите ПК перед изменением настроек IPv4', 409)
                updated['network'] = pc_network(data['network'])
            if 'groupId' in data:
                gid = data['groupId']
                if gid is None or gid == '':
                    updated.pop('groupId', None)
                else:
                    if not isinstance(gid, str) or not any(g['id'] == gid for g in self.graph.get('groups', [])):
                        raise RequestError('Указанная подкарта не найдена')
                    updated['groupId'] = gid
            if 'ram' in data or 'cpus' in data:
                if node.get('kind', 'router') not in ('router', 'qemu'):
                    raise RequestError('Настройки RAM/vCPU доступны только для CHR и QEMU')
                if self.status(slot) not in ('stopped', 'error'):
                    raise RequestError('Остановите роутер перед изменением RAM/vCPU', 409)
                if 'ram' in data:
                    if data['ram'] not in VALID_RAM:
                        raise RequestError(f'Допустимые значения RAM (МиБ): {VALID_RAM}')
                    updated['ram'] = data['ram']
                if 'cpus' in data:
                    if data['cpus'] not in VALID_CPUS:
                        raise RequestError(f'Допустимое число vCPU: {VALID_CPUS}')
                    updated['cpus'] = data['cpus']
            try:
                design_fields = validate_design_node_fields(data, updated['ports'])
            except ValueError as exc:
                raise RequestError(str(exc)) from exc
            for dk, dv in design_fields.items():
                if dv is None:
                    updated.pop(dk, None)
                else:
                    updated[dk] = dv
            nodes = [updated if item['id'] == slot else item for item in self.graph['nodes']]
            self.commit({**self.graph, 'nodes': nodes})
            if (node.get('kind') in ('switch', 'device') and ('ports' in data or 'portPlan' in data)):
                self.patch_fabric()

    def delete_nodes(self, slots):
        with self.lock:
            selected = {node['id'] for node in self.lookup_selection(slots)}
            if any(self.status(slot) not in ('stopped', 'error') for slot in selected):
                raise RequestError('Сначала остановите устройства перед удалением', 409)
            nodes = [node for node in self.graph['nodes'] if node['id'] not in selected]
            links = [link for link in self.graph['links']
                     if link['a'][0] not in selected and link['b'][0] not in selected]
            self.commit({**self.graph, 'nodes': nodes, 'links': links})
            for slot in selected:
                self.runs.pop(slot, None)
            self.patch_fabric()
            self.wake_carrier.set()

    def _group_descendants(self, root_gid):
        groups = self.graph.get('groups', [])
        res = {root_gid}
        changed = True
        while changed:
            changed = False
            for g in groups:
                if g.get('parentGroupId') in res and g['id'] not in res:
                    res.add(g['id'])
                    changed = True
        return res

    def add_group(self, data):
        with self.lock:
            groups = list(self.graph.get('groups', []))
            if len(groups) >= MAX_DEVICES:
                raise RequestError('Достигнут предел числа подкарт')
            raw_name = data.get('name', '')
            if not isinstance(raw_name, str) or not raw_name.strip() or len(raw_name.strip()) > 48:
                raise RequestError('Укажите название подкарты (до 48 символов)')
            name = raw_name.strip()
            comment = validate_comment(data.get('comment', '')) if data.get('comment') else ''
            parent_gid = data.get('parentGroupId') or None
            if parent_gid is not None and not any(g['id'] == parent_gid for g in groups):
                raise RequestError('Родительская подкарта не найдена')
            node_ids = data.get('nodeIds') or []
            if not isinstance(node_ids, list) or any(type(i) is not int for i in node_ids):
                raise RequestError('Некорректный список nodeIds')
            selected = set(node_ids)
            if 'x' in data and 'y' in data:
                x, y = self.coordinates(data)
            else:
                pts = [(n['x'], n['y']) for n in self.graph['nodes'] if n['id'] in selected]
                x = max(0, min(MAX_COORD, int(sum(p[0] for p in pts) / len(pts)))) if pts else 200
                y = max(0, min(MAX_COORD, int(sum(p[1] for p in pts) / len(pts)))) if pts else 200
            gid = f'g-{secrets.token_hex(4)}'
            grp = {'id': gid, 'name': name, 'comment': comment, 'x': x, 'y': y}
            if parent_gid:
                grp['parentGroupId'] = parent_gid
            nodes = [{**n, 'groupId': gid} if n['id'] in selected else n for n in self.graph['nodes']]
            self.commit({**self.graph, 'groups': [*groups, grp], 'nodes': nodes})
            return grp

    def edit_group(self, gid, data):
        with self.lock:
            groups = list(self.graph.get('groups', []))
            grp = next((g for g in groups if g['id'] == gid), None)
            if not grp:
                raise RequestError('Подкарта не найдена', 404)
            updated = grp.copy()
            dx = dy = 0
            if 'name' in data:
                raw_name = data['name']
                if not isinstance(raw_name, str) or not raw_name.strip() or len(raw_name.strip()) > 48:
                    raise RequestError('Укажите название подкарты (до 48 символов)')
                updated['name'] = raw_name.strip()
            if 'comment' in data:
                updated['comment'] = validate_comment(data['comment'])
            if 'x' in data and 'y' in data:
                nx, ny = self.coordinates(data)
                dx, dy = nx - grp['x'], ny - grp['y']
                updated['x'], updated['y'] = nx, ny
            if 'expanded' in data:
                if data['expanded']:
                    updated['expanded'] = True
                else:
                    updated.pop('expanded', None)
            if 'rackUnits' in data:
                ru = data['rackUnits']
                if type(ru) is not int or not 12 <= ru <= 52:
                    raise RequestError('Высота шкафа должна быть от 12 до 52U')
                updated['rackUnits'] = ru
            if 'kind' in data and data['kind'] in ('submap', 'rack', 'building'):
                updated['kind'] = data['kind']
            if 'parentGroupId' in data:
                pg = data['parentGroupId'] or None
                if pg is None:
                    updated.pop('parentGroupId', None)
                else:
                    if pg in self._group_descendants(gid) or not any(g['id'] == pg for g in groups):
                        raise RequestError('Некорректная родительская подкарта (цикл или не найдена)')
                    updated['parentGroupId'] = pg
            nodes = list(self.graph['nodes'])
            if (dx or dy) and updated.get('expanded'):
                sub_tree = self._group_descendants(gid)
                nodes = [
                    {**n, 'x': max(0, min(MAX_COORD, n['x'] + dx)), 'y': max(0, min(MAX_COORD, n['y'] + dy))}
                    if n.get('groupId') in sub_tree else n
                    for n in nodes
                ]
                groups = [
                    {**g, 'x': max(0, min(MAX_COORD, g['x'] + dx)), 'y': max(0, min(MAX_COORD, g['y'] + dy))}
                    if g['id'] != gid and g['id'] in sub_tree else g
                    for g in groups
                ]
            if isinstance(data.get('addNodes'), list):
                add_set = {i for i in data['addNodes'] if type(i) is int}
                nodes = [{**n, 'groupId': gid} if n['id'] in add_set else n for n in nodes]
            if isinstance(data.get('removeNodes'), list):
                rem_set = {i for i in data['removeNodes'] if type(i) is int}
                nodes = [{k: v for k, v in n.items() if k != 'groupId'} if n['id'] in rem_set and n.get('groupId') == gid else n for n in nodes]
            new_groups = [updated if g['id'] == gid else g for g in groups]
            self.commit({**self.graph, 'groups': new_groups, 'nodes': nodes})

    def delete_group(self, gid):
        with self.lock:
            groups = list(self.graph.get('groups', []))
            grp = next((g for g in groups if g['id'] == gid), None)
            if not grp:
                raise RequestError('Подкарта не найдена', 404)
            parent = grp.get('parentGroupId')
            new_groups = []
            for g in groups:
                if g['id'] == gid:
                    continue
                if g.get('parentGroupId') == gid:
                    g = {**g, 'parentGroupId': parent} if parent else {k: v for k, v in g.items() if k != 'parentGroupId'}
                new_groups.append(g)
            nodes = []
            for n in self.graph['nodes']:
                if n.get('groupId') == gid:
                    n = {**n, 'groupId': parent} if parent else {k: v for k, v in n.items() if k != 'groupId'}
                nodes.append(n)
            self.commit({**self.graph, 'groups': new_groups, 'nodes': nodes})

    def power_group(self, gid, action):
        with self.lock:
            if not any(g['id'] == gid for g in self.graph.get('groups', [])):
                raise RequestError('Подкарта не найдена', 404)
            tree = self._group_descendants(gid)
            ids = [n['id'] for n in self.graph['nodes'] if n.get('groupId') in tree and n.get('kind', 'router') in STARTABLE]
        if ids:
            self.power_selected(ids, action)

    def clone_group(self, gid, data):
        with self.lock:
            groups = list(self.graph.get('groups', []))
            src_grp = next((g for g in groups if g['id'] == gid), None)
            if not src_grp:
                raise RequestError('Подкарта не найдена', 404)
            tree = self._group_descendants(gid)
            nodes = list(self.graph['nodes'])
            src_members = [n for n in nodes if n.get('groupId') in tree]
            next_id = self.graph['next_id']
            if len(nodes) + len(src_members) > MAX_DEVICES or next_id + len(src_members) - 1 > MAX_SLOTS:
                raise RequestError('Недостаточно свободных слотов для клонирования подкарты', 409)
            if len(groups) + len(tree) > MAX_DEVICES:
                raise RequestError('Достигнут предел числа подкарт')

            existing_gnames = {g['name'] for g in groups}
            raw_new_name = (data.get('name') or '').strip() if isinstance(data.get('name'), str) else ''
            replace_from = (data.get('replaceFrom') or '') if isinstance(data.get('replaceFrom'), str) else ''
            replace_to = (data.get('replaceTo') or '') if isinstance(data.get('replaceTo'), str) else ''

            if not raw_new_name:
                m = re.match(r'^(.*?)(\d+)$', src_grp['name'])
                if m:
                    prefix, num = m.group(1), int(m.group(2))
                    cand_num = num + 1
                    while f'{prefix}{cand_num}' in existing_gnames:
                        cand_num += 1
                    raw_new_name = f'{prefix}{cand_num}'[:48]
                    if not replace_from and not replace_to:
                        replace_from, replace_to = str(num), str(cand_num)
                else:
                    idx = 2
                    cand = f'{src_grp["name"][:40]} ({idx})'
                    while cand in existing_gnames:
                        idx += 1
                        cand = f'{src_grp["name"][:40]} ({idx})'
                    raw_new_name = cand

            def sub_text(txt):
                if replace_from and replace_to and txt:
                    return txt.replace(replace_from, replace_to)
                return txt

            used_names = {n['name'].lower() for n in nodes}

            def unique_node_name(old_name):
                cand = sub_text(old_name) if (replace_from and replace_to) else f'{old_name}_2'
                cand = re.sub(r'[^A-Za-z0-9_-]+', '-', cand).strip('_-') or 'Node'
                if not re.match(r'^[A-Za-z0-9]', cand):
                    cand = 'N' + cand
                cand = cand[:21]
                if cand.lower() not in used_names and NAME.fullmatch(cand):
                    used_names.add(cand.lower())
                    return cand
                base = cand[:18]
                idx = 2
                while f'{base}_{idx}'.lower() in used_names:
                    idx += 1
                res = f'{base}_{idx}'[:21]
                used_names.add(res.lower())
                return res

            gid_map = {}
            new_groups = list(groups)
            src_grps = [g for g in groups if g['id'] in tree]
            for g in src_grps:
                new_gid = f'g-{secrets.token_hex(4)}'
                gid_map[g['id']] = new_gid

            dx, dy = 40, 320
            for g in src_grps:
                new_gid = gid_map[g['id']]
                cloned_g = {
                    'id': new_gid,
                    'name': (raw_new_name if g['id'] == gid else sub_text(g['name']))[:48],
                    'comment': validate_comment(sub_text(g.get('comment', ''))),
                    'x': max(0, min(MAX_COORD, g['x'] + dx)),
                    'y': max(0, min(MAX_COORD, g['y'] + dy)),
                }
                if g['id'] == gid:
                    if src_grp.get('parentGroupId'):
                        cloned_g['parentGroupId'] = src_grp['parentGroupId']
                elif g.get('parentGroupId') in gid_map:
                    cloned_g['parentGroupId'] = gid_map[g['parentGroupId']]
                new_groups.append(cloned_g)

            slot_map = {}
            cloned_nodes = []
            cur_slot = next_id
            for n in src_members:
                old_slot = n['id']
                slot_map[old_slot] = cur_slot
                cn = {
                    'id': cur_slot,
                    'name': unique_node_name(n['name']),
                    'kind': n.get('kind', 'router'),
                    'ports': list(n['ports']),
                    'x': max(0, min(MAX_COORD, n['x'] + dx)),
                    'y': max(0, min(MAX_COORD, n['y'] + dy)),
                    'groupId': gid_map[n['groupId']],
                }
                if 'comment' in n:
                    cn['comment'] = validate_comment(sub_text(n['comment']))
                if 'portNames' in n:
                    cn['portNames'] = dict(n['portNames'])
                if cn['kind'] == 'router':
                    cn['management'] = n.get('management', MAX_PORTS + 1)
                    if 'model' in n:
                        cn['model'] = n['model']
                    if 'ram' in n:
                        cn['ram'] = n['ram']
                    if 'cpus' in n:
                        cn['cpus'] = n['cpus']
                    if 'image' in n:
                        cn['image'] = n['image']
                    if 'config' in n:
                        cn['config'] = n['config']
                    if 'role' in n:
                        cn['role'] = n['role']
                    if 'script' in n and n['script']:
                        cn['script'] = validate_script(sub_text(n['script']))
                elif cn['kind'] == 'pc':
                    cn['network'] = dict(n.get('network', PC_NETWORK))
                cloned_nodes.append(cn)
                cur_slot += 1

            cloned_links = []
            for l in self.graph['links']:
                a_id, a_p = l['a']
                b_id, b_p = l['b']
                if a_id in slot_map and b_id in slot_map:
                    cloned_links.append({
                        'id': secrets.token_hex(6),
                        'a': [slot_map[a_id], a_p],
                        'b': [slot_map[b_id], b_p],
                    })

            self.commit({
                **self.graph,
                'nodes': [*nodes, *cloned_nodes],
                'links': [*self.graph['links'], *cloned_links],
                'groups': new_groups,
                'next_id': cur_slot,
            })
            if any(n['kind'] in ('switch', 'nat') for n in cloned_nodes):
                self.patch_fabric()
            return next(g for g in new_groups if g['id'] == gid_map[gid])

    def endpoint(self, data):
        if not isinstance(data, list) or len(data) != 2:
            raise RequestError('Выберите порт устройства')
        node = self.lookup(data[0])
        if type(data[1]) is not int or data[1] not in node['ports']:
            raise RequestError('У этого устройства нет такого порта')
        return data

    def update_link(self, data, delete=False):
        with self.lock:
            links = self.graph['links']
            if delete:
                keep = [link for link in links if link['id'] != data]
                if len(keep) == len(links):
                    raise RequestError('Соединение уже удалено', 404)
                links = keep
            else:
                first, second = self.endpoint(data.get('a')), self.endpoint(data.get('b'))
                if first[0] == second[0]:
                    raise RequestError('Выберите порты на двух разных устройствах')
                if any(first in (link['a'], link['b']) or second in (link['a'], link['b']) for link in links):
                    raise RequestError('Порт уже подключён. Сначала удалите существующий кабель.', 409)
                link = {'id': secrets.token_hex(6), 'a': first, 'b': second}
                links = [*links, link]
            self.commit({**self.graph, 'links': links})
            self.patch_fabric()
            self.wake_carrier.set()

    def status(self, slot):
        run = self.runs.get(slot)
        if not run:
            return 'stopped'
        return run.status

    def snapshot(self):
        with self.lock:
            nodes = []
            nat = self.fabric.call(self.fabric.nat_status())
            for node in self.graph['nodes']:
                slot = node['id']
                kind = node.get('kind', 'router')
                if kind not in STARTABLE:
                    status = nat.get(slot, 'error') if kind == 'nat' else 'running'
                    result = {**node, 'status': status}
                    if kind == 'nat':
                        result.update(subnet=f'10.78.{slot}.0/24', gateway=f'10.78.{slot}.2')
                        if status == 'error':
                            result['error'] = 'Не удалось запустить выход через NAT'
                    elif kind == 'device':
                        m = DESIGN_MODELS.get(result.get('model') or '')
                        if m:
                            result['modelInfo'] = {
                                'label': m['label'], 'note': m['note'], 'specs': m.get('specs'),
                                'category': m.get('category', ''), 'vendor': m.get('vendor', 'infra'),
                                'hardware': m.get('hardware'),
                            }
                    nodes.append(result)
                    continue
                run = self.runs.get(slot)
                status = self.status(slot)
                result = {**node, 'status': status}
                if status == 'starting':
                    result['phase'] = run.phase
                if status == 'error':
                    result['error'] = run.error or 'Процесс QEMU завершился. Проверьте журнал в run/.'
                if status == 'running' and kind == 'pc':
                    result['console'] = True
                if status == 'running' and kind == 'router':
                    result.update(console=True, ready=sorted(run.ports_ready), **self.public_ports(slot))
                    if run.management_error:
                        result['managementError'] = run.management_error
                    if run.script_error:
                        result['scriptError'] = run.script_error
                if status == 'running' and kind == 'qemu':
                    result.update(console=True, **self.public_ports(slot))
                if kind in ('router', 'qemu'):
                    result['hasDisk'] = self.path(slot, 'qcow2').is_file()
                    model_id = result.get('model') or ('CHR' if kind == 'router' else 'generic-qcow2')
                    result['model'] = model_id
                    m = MIKROTIK_MODELS.get(model_id) or VENDOR_MODELS.get(model_id)
                    if m:
                        result['modelInfo'] = {
                            'label': m['label'],
                            'note': m['note'],
                            'specs': m.get('specs'),
                            'category': m.get('category', ''),
                            'vendor': m.get('vendor', 'mikrotik'),
                            'defaultRam': m.get('defaultRam', 256),
                            'defaultCpus': m.get('defaultCpus', 1),
                            **({'wifiRadios': m['wifiRadios']} if m.get('wifiRadios') else {}),
                        }
                    result['ram'], result['cpus'] = router_resources(node)
                    if kind == 'router' and not result.get('image'):
                        if default_img := self.images.default_image_id():
                            result['effectiveImage'] = default_img
                nodes.append(result)
            captures = self.fabric.call(self.fabric.capture_status())
            link_stats = self.fabric.call(self.fabric.link_stats_status())
            return {'nodes': nodes, 'links': self.graph['links'], 'groups': list(self.graph.get('groups', [])),
                    'notes': list(self.graph.get('notes', [])), 'uiMode': self.graph.get('uiMode', 'lab'),
                    'captures': captures, 'linkStats': link_stats}

    def credentials(self, slot):
        with self.lock:
            self.lookup(slot)
            if self.status(slot) != 'running':
                raise RequestError('Запустите устройство', 409)
            ready = self.path(slot, 'ready')
            if not ready.is_file():
                raise RequestError('Начальная настройка RouterOS не завершена', 409)
            return {'username': 'admin', 'password': ready.read_text().strip()}

    def all_credentials(self):
        with self.lock:
            result = []
            for node in self.graph['nodes']:
                if node.get('kind', 'router') != 'router':
                    continue
                slot = node['id']
                ready = self.path(slot, 'ready')
                result.append({
                    'id': slot, 'name': node['name'], 'model': node.get('model') or 'CHR',
                    'comment': node.get('comment', ''), 'status': self.status(slot),
                    'username': 'admin', 'password': ready.read_text().strip() if ready.is_file() else None,
                    **self.public_ports(slot),
                })
            return {'routers': result}

    def export_config(self, slot):
        with self.lock:
            node = dict(self.lookup(slot))
        if node.get('kind', 'router') != 'router':
            raise RequestError('Экспорт доступен только для MikroTik')
        if self.status(slot) != 'running':
            raise RequestError('Запустите устройство для экспорта', 409)
        creds = self.credentials(slot)
        try:
            raw = self.mcp._ssh_exec(slot, creds['username'], creds['password'],
                                     '/export show-sensitive', timeout=60)
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            raise RequestError(f'Не удалось выполнить /export: {exc}', 502) from exc
        model = node.get('model') or 'CHR'
        header = [
            f'# MikroTik Lab export: {node["name"]} ({model})',
            *(f'# {line}' for line in node.get('comment', '').splitlines()),
            f'# Generated {time.strftime("%Y-%m-%d %H:%M:%S")} — interface names match real {model}.',
            '# Lab management interface, service ACL and certificates removed.',
            '# Apply on a reset device: /system reset-configuration no-defaults=yes run-after-reset=file.rsc',
            '',
        ]
        text = '\n'.join(header + portable_export(raw)) + '\n'
        safe = re.sub(r'[^A-Za-z0-9_.-]+', '_', f'{node["name"]}-{model}')
        return f'{safe}.rsc', text

    def export_production_config(self, slot):
        fname, portable_text = self.export_config(slot)
        with self.lock:
            node = dict(self.lookup(slot))
        model = node.get('model') or 'CHR'
        adapted = adapt_export_for_hardware(portable_text, model=model)
        return {'filename': fname.replace('.rsc', '-prod.rsc'), **adapted}

    def list_node_snapshots(self, slot):
        with self.lock:
            node = dict(self.lookup(slot))
            if node.get('kind', 'router') not in ('router', 'qemu'):
                raise RequestError('Снимки доступны только для CHR и QEMU')
            overlay = self.path(slot, 'qcow2')
            exists = overlay.is_file()
        if not exists:
            return {'hasDisk': False, 'snapshots': []}
        proc = subprocess.run(['qemu-img', 'snapshot', '-l', str(overlay)],
                              capture_output=True, text=True, timeout=10)
        snaps = []
        for line in proc.stdout.splitlines()[2:]:
            parts = line.split(None, 5)
            if len(parts) >= 5 and parts[0].isdigit():
                snaps.append({'id': parts[0], 'tag': parts[1], 'size': parts[2], 'date': f'{parts[3]} {parts[4]}'})
        return {'hasDisk': True, 'snapshots': snaps}

    def manage_node_snapshot(self, slot, action, name):
        tag = (name or '').strip()
        if not re.fullmatch(r'[A-Za-z0-9_.-]{1,32}', tag):
            raise RequestError('Имя снимка: 1–32 латинских символа, цифры, _ . -')
        with self.lock:
            node = dict(self.lookup(slot))
            if node.get('kind', 'router') not in ('router', 'qemu'):
                raise RequestError('Снимки доступны только для CHR и QEMU')
            if self.status(slot) not in ('stopped', 'error'):
                raise RequestError('Остановите роутер перед созданием или откатом снимка .qcow2', 409)
            overlay = self.path(slot, 'qcow2')
            if not overlay.is_file():
                raise RequestError('У роутера ещё не создан диск .qcow2 (сначала запустите его хотя бы раз)', 409)
        flag = {'create': '-c', 'apply': '-a', 'delete': '-d'}.get(action)
        if not flag:
            raise RequestError('Укажите действие: create, apply или delete')
        proc = subprocess.run(['qemu-img', 'snapshot', flag, tag, str(overlay)],
                              capture_output=True, text=True, timeout=20)
        if proc.returncode != 0:
            raise RequestError(f'Ошибка qemu-img: {(proc.stderr or proc.stdout).strip()[:200]}', 500)
        return self.list_node_snapshots(slot)

    def compare_configs(self, slot_a, slot_b):
        _, txt_a = self.export_config(slot_a)
        _, txt_b = self.export_config(slot_b)
        with self.lock:
            name_a = self.lookup(slot_a)['name']
            name_b = self.lookup(slot_b)['name']
        clean = lambda t: [l for l in t.splitlines() if not l.startswith('# Generated ')]
        lines_a, lines_b = clean(txt_a), clean(txt_b)
        diff = list(difflib.unified_diff(lines_a, lines_b, fromfile=name_a, tofile=name_b, lineterm='', n=3))
        return {'aName': name_a, 'bName': name_b, 'identical': len(diff) == 0, 'lines': diff[:800]}

    def add_note(self, data):
        with self.lock:
            notes = list(self.graph.get('notes', []))
            if len(notes) >= MAX_DEVICES:
                raise RequestError('Достигнут предел числа заметок')
            x, y = self.coordinates(data)
            text = (data.get('text') or '').strip() if isinstance(data.get('text'), str) else ''
            if not text or len(text) > 400:
                raise RequestError('Введите текст заметки (до 400 символов)')
            color = data.get('color', 'yellow')
            if color not in ('yellow', 'blue', 'green', 'pink'):
                color = 'yellow'
            note = {'id': f'n-{secrets.token_hex(4)}', 'text': text, 'x': x, 'y': y, 'color': color}
            self.commit({**self.graph, 'notes': [*notes, note]})
            return note

    def edit_note(self, nid, data):
        with self.lock:
            notes = list(self.graph.get('notes', []))
            note = next((n for n in notes if n['id'] == nid), None)
            if not note:
                raise RequestError('Заметка не найдена', 404)
            updated = dict(note)
            if 'text' in data:
                txt = (data.get('text') or '').strip() if isinstance(data.get('text'), str) else ''
                if not txt or len(txt) > 400:
                    raise RequestError('Введите текст заметки (до 400 символов)')
                updated['text'] = txt
            if 'x' in data and 'y' in data:
                updated['x'], updated['y'] = self.coordinates(data)
            if data.get('color') in ('yellow', 'blue', 'green', 'pink'):
                updated['color'] = data['color']
            self.commit({**self.graph, 'notes': [updated if n['id'] == nid else n for n in notes]})

    def delete_note(self, nid):
        with self.lock:
            notes = [n for n in self.graph.get('notes', []) if n['id'] != nid]
            if len(notes) == len(self.graph.get('notes', [])):
                raise RequestError('Заметка не найдена', 404)
            self.commit({**self.graph, 'notes': notes})

    def export_all(self):
        buf = io.BytesIO()
        with self.lock:
            slots = [n['id'] for n in self.graph['nodes'] if n.get('kind', 'router') == 'router']
        count, failures = 0, []
        with ZipFile(buf, 'w', ZIP_DEFLATED) as archive:
            creds = []
            for slot in slots:
                if self.status(slot) != 'running':
                    continue
                try:
                    name, text = self.export_config(slot)
                except RequestError as exc:
                    archive.writestr(f'ERROR-{slot}.txt', str(exc))
                    failures.append(f'{slot}: {exc}')
                    continue
                archive.writestr(name, text)
                count += 1
            for item in self.all_credentials()['routers']:
                creds.append(f"{item['name']}\t{item['model']}\tadmin\t{item['password'] or '-'}\t"
                             f"winbox:{item['winbox']}\tssh:{item['ssh']}\thttp:{item['http']}")
            archive.writestr('CREDENTIALS.tsv', 'NAME\tMODEL\tUSER\tPASSWORD\tWINBOX\tSSH\tHTTP\n' + '\n'.join(creds) + '\n')
        if not count and failures:
            raise RequestError('Экспорт запущенных MikroTik завершился ошибкой. ' + ' | '.join(failures), 502)
        if not count:
            raise RequestError('Нет запущенных MikroTik для экспорта', 409)
        return buf.getvalue()

    def console_session(self, slot, data, method):
        with self.lock:
            if self.lookup(slot).get('kind', 'router') not in ('router', 'qemu'):
                raise RequestError('Последовательный порт доступен только на CHR и QEMU', 404)
            run = self.runs.get(slot)
            if run is None or run.status != 'running':
                raise RequestError('Консоль доступна после начальной настройки роутера', 409)
            session = run.console
            if method == 'POST' and 'token' not in data:
                if session and not session.closed and time.monotonic() - session.used < 15:
                    raise RequestError('Консоль уже открыта. Закройте её в другой вкладке.', 409)
                if session:
                    session.close()
                try:
                    run.console = SerialSession(self.path(slot, 'serial'))
                except OSError as exc:
                    raise RequestError('Последовательный порт QEMU пока недоступен', 409) from exc
                return {'token': run.console.token}
            if session is None or session.token != data.get('token'):
                raise RequestError('Сеанс консоли завершён', 409)
            if method == 'DELETE':
                session.close()
                run.console = None
                return {}
        try:
            incoming = data.get('input', '')
            if not isinstance(incoming, str) or len(incoming) > 5500:
                raise ValueError()
            incoming = base64.b64decode(incoming, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise RequestError('Некорректный ввод консоли') from exc
        return session.exchange(incoming)

    def pc_command(self, slot, command):
        if not isinstance(command, str) or not command or len(command) > 1024 or not command.isprintable():
            raise RequestError('Введите одну команду длиной до 1024 символов')
        with self.lock:
            if self.lookup(slot).get('kind') != 'pc':
                raise RequestError('Терминал сетевой диагностики доступен только на ПК', 404)
            run = self.runs.get(slot)
            if not run or run.status != 'running':
                raise RequestError('Сначала запустите ПК', 409)
            pc = run.pc
        try:
            return pc.execute(command)
        except (ValueError, RuntimeError, OSError) as exc:
            raise RequestError(str(exc), 409) from exc

    @staticmethod
    def validate_config_name(name):
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9_-]+\.rsc', name):
            raise RequestError('Некорректное имя файла шаблона .rsc')
        path = ASSET / 'configs' / name
        if not path.is_file():
            raise RequestError(f'Шаблон {name} не найден в каталоге configs/', 404)
        return name

    @staticmethod
    def list_configs():
        cfg_dir = ASSET / 'configs'
        if not cfg_dir.is_dir():
            return []
        items = []
        for path in sorted(cfg_dir.glob('*.rsc')):
            if path.is_file():
                items.append({'name': path.name, 'size': path.stat().st_size})
        return items

    @staticmethod
    def public_ports(slot):
        return {
            'http': 18000 + slot,
            'https': 18400 + slot,
            'winbox': 18800 + slot,
            'api': 17000 + slot,
            'apiSsl': 17300 + slot,
            'ssh': 17600 + slot,
        }

    @staticmethod
    def internal_ports(slot):
        return {
            'http': 19200 + slot,
            'https': 19500 + slot,
            'winbox': 19800 + slot,
            'api': 20100 + slot,
            'apiSsl': 20400 + slot,
            'ssh': 20700 + slot,
        }

    def sync_gateway(self):
        if not self.gateway.ready:
            return
        active = {}
        with self.lock:
            nodes_copy = list(self.graph['nodes'])
        for node in nodes_copy:
            slot = node['id']
            if node.get('kind', 'router') != 'router' or self.status(slot) != 'running':
                continue
            ready = self.path(slot, 'ready')
            if not ready.is_file():
                continue
            internal = self.internal_ports(slot)
            active[node['name']] = {
                'http_port': internal['http'],
                'api_port': internal['api'],
                'password': ready.read_text().strip(),
                'model': node.get('model') or 'CHR',
                'comment': node.get('comment', ''),
            }
        self.gateway.sync_routers(active)

    def install_package(self, slot, package_name):
        with self.lock:
            node = self.lookup(slot)
            if node.get('kind', 'router') != 'router':
                raise RequestError('Пакеты .npk устанавливаются только на CHR')
            if self.status(slot) != 'running':
                raise RequestError('Запустите роутер перед установкой пакета')
            creds = self.credentials(slot)
            img_id = node.get('image') or self.images.default_image_id()
            if not img_id:
                raise RequestError('Не определена версия прошивки роутера')
            version = img_id.removeprefix('chr-')
        pkg_path = self.images.get_package_file(version, package_name)
        self.upload_router_file(slot, creds['username'], creds['password'], pkg_path)
        try:
            self.mcp._ssh_exec(slot, creds['username'], creds['password'], '/system/reboot', timeout=10)
        except (OSError, RuntimeError, subprocess.SubprocessError):
            pass
        return {'package': pkg_path.name, 'version': version, 'rebooting': True}

    def upload_router_file(self, slot, user, password, path):
        port = self.internal_ports(slot)['ssh']
        cmd = [
            '/usr/bin/scp', '-O',
            '-o', 'StrictHostKeyChecking=no',
            '-o', 'UserKnownHostsFile=/dev/null',
            '-o', 'LogLevel=ERROR',
            '-o', 'ConnectTimeout=6',
            '-o', 'PubkeyAuthentication=no',
            '-o', 'PreferredAuthentications=password',
            '-P', str(port),
            str(path),
            f'{user}@127.0.0.1:/{path.name}',
        ]
        res = run_password_ssh(cmd, password, timeout=60)
        if res.returncode != 0:
            raise RequestError(f'Не удалось загрузить {path.name}: {(res.stderr or res.stdout).strip()}')

    def monitor_management(self):
        last_gw_sync = 0.0
        while not self.closing.wait(1):
            now = time.monotonic()
            with self.lock:
                for slot, run in self.runs.items():
                    if run.console and now - run.console.used > 15:
                        run.console.close()
                        run.console = None
                    if (run.kind != 'router' or run.status != 'running' or run.webfig_disabled
                            or run.last_probe > now - 6):
                        continue
                    run.last_probe = now
                    self.probes.submit(self.check_management, slot, run)
            if self.gateway.ready and now - last_gw_sync >= 4.0:
                last_gw_sync = now
                self.probes.submit(self.sync_gateway)

    def check_management(self, slot, run):
        ready = {protocol for protocol, port in self.public_ports(slot).items()
                 if protocol in ('http', 'https') and self.probe(port, protocol)}
        with self.lock:
            if self.runs.get(slot) is run and run.status == 'running':
                run.ports_ready = ready
                if len(ready) == 2:
                    run.management_error = ''
                elif 'http' in ready:
                    run.management_error = ''
                else:
                    missing = '/'.join(protocol.upper() for protocol in ('http', 'https') if protocol not in ready)
                    run.management_error = f'WebFig не отвечает по {missing}. Консоль доступна.'

    def forward_options(self, slot):
        public = self.public_ports(slot)
        internal = self.internal_ports(slot)
        destinations = {'http': 80, 'https': 443, 'winbox': 8291, 'api': 8728, 'apiSsl': 8729, 'ssh': 22}
        forwards = [(public[protocol], internal[protocol]) for protocol in destinations]
        rules = [f'hostfwd=tcp:127.0.0.1:{internal[protocol]}-10.77.0.15:{destination}'
                 for protocol, destination in destinations.items()]
        return ','.join(rules), forwards

    def select_image(self, image_id=None, progress_cb=None):
        with self.image_lock:
            return self.images.resolve_for_boot(image_id, progress_cb=progress_cb)

    def used_images(self):
        with self.lock:
            return {node['image'] for node in self.graph['nodes']
                    if node.get('kind', 'router') in ('router', 'qemu') and node.get('image')}

    def power_selected(self, slots, action):
        if action not in ('start', 'stop'):
            raise RequestError('Выберите запуск или остановку выделенных устройств')
        operation = self.start if action == 'start' else self.stop
        with self.lock:
            for node in self.lookup_selection(slots):
                slot = node['id']
                if node.get('kind', 'router') in STARTABLE:
                    operation(slot)

    def start(self, slot=None):
        with self.lock:
            nodes = self.graph['nodes'] if slot is None else [self.lookup(slot)]
            for node in nodes:
                kind = node.get('kind', 'router')
                if kind not in STARTABLE:
                    continue
                key = node['id']
                if self.status(key) not in ('stopped', 'error'):
                    continue
                run = self.runs[key] = RouterRun(kind=kind)
                for endpoint in list(self.carriers):
                    if endpoint[0] == key:
                        del self.carriers[endpoint]
                self.work.submit(
                    self.boot_pc if kind == 'pc' else (self.boot_qemu if kind == 'qemu' else self.boot),
                    node, run,
                )

    def boot_pc(self, node, run):
        slot = node['id']
        with self.lock:
            if run.cancelled.is_set():
                run.status = 'stopped'
                return
            run.status = 'starting'
            run.phase = 'Настройка сетевого интерфейса ПК'
        pc = None
        try:
            listen_ports = self.fabric.call(self.fabric.listen(slot, node['ports']))
            with self.path(slot, 'log').open('wb') as log:
                pc = TestPc(listen_ports[0], self.mac(slot, node['ports'][0]), node.get('network', PC_NETWORK), log)
            with self.lock:
                run.pc = pc
                run.process = pc.process
                self.children.add(pc.process)
                self.wake_carrier.set()
                if run.cancelled.is_set():
                    pc.process.terminate()
            pc.wait_ready()
            with self.lock:
                if not run.cancelled.is_set():
                    run.status = 'running'
                    return
        except RUNTIME_ERRORS as exc:
            run.error = f'{run.phase}: {exc}'
        self.finish(slot, run)

    def boot_qemu(self, node, run):
        """Boot a generic/multi-vendor x86_64 QEMU VM (OpenWrt, Alpine, Debian, VyOS, Cisco, Arista)."""
        slot = node['id']
        with self.lock:
            if run.cancelled.is_set():
                run.status = 'stopped'
                return
            run.status = 'starting'
            run.phase = 'Подготовка образа диска'
        process = None
        handed_off = False
        overlay = self.path(slot, 'qcow2')
        try:
            def update_phase(text):
                with self.lock:
                    if not run.cancelled.is_set():
                        run.phase = text

            img_id = node.get('image')
            profile = VENDOR_MODELS.get(node.get('model') or 'generic-qcow2', {})
            if not img_id and profile.get('recommendedFeed'):
                feed_id = profile['recommendedFeed']
                try:
                    image_path = self.images.get_image_path(feed_id)
                    img_id = feed_id
                except ImageError:
                    dl = self.images.start_vendor_download(feed_id)
                    state = self.images.downloads.get(feed_id)
                    while state and not state['done'].wait(0.5):
                        pub = self.images._download_public(state)
                        update_phase(pub['phase'] if pub['total'] <= 0 else f"Скачивание {feed_id}: {pub['percent']}%")
                    if state and state['status'] != 'done':
                        raise RuntimeError(state['error'] or f'Не удалось скачать образ {feed_id}')
                    image_path = self.images.get_image_path(feed_id)
                    img_id = feed_id
            elif img_id:
                image_path = self.images.get_image_path(img_id)
            else:
                raise RuntimeError('Выберите или загрузите .qcow2/.img образ в разделе «Прошивки»')

            with self.lock:
                if node.get('image') != img_id:
                    nodes = [{**item, 'image': img_id} if item['id'] == slot else item for item in self.graph['nodes']]
                    self.commit({**self.graph, 'nodes': nodes})

            if not overlay.is_file():
                fmt = detect_disk_format(image_path)
                subprocess.run(['qemu-img', 'create', '-q', '-f', 'qcow2', '-F', fmt,
                                '-b', str(image_path), str(overlay)], check=True, timeout=30)

            for kind in ('serial', 'qmp'):
                self.path(slot, kind).unlink(missing_ok=True)
            nic_driver = node.get('nicDriver') or profile.get('nicDriver', 'virtio-net-pci')
            ram, cpus = router_resources(node)
            ports = self.fabric.call(self.fabric.listen(slot, node['ports']))
            command = [
                'qemu-system-x86_64', '-name', node['name'], '-machine', 'pc,accel=kvm:tcg', '-cpu', 'max',
                '-smp', str(cpus), '-m', str(ram), '-display', 'none', '-monitor', 'none',
                '-qmp', f'unix:{self.path(slot, "qmp")},server=on,wait=off',
                '-serial', f'unix:{self.path(slot, "serial")},server=on,wait=off',
                '-drive', f'file={overlay},format=qcow2,if=ide', '-boot', 'order=c',
                '-object', 'rng-random,id=lab-rng,filename=/dev/urandom',
                '-device', 'virtio-rng-pci,rng=lab-rng,addr=0x03',
            ]
            for idx, (port, listener) in enumerate(zip(node['ports'], ports), start=1):
                dev = self.nic(f'nic{port}', f'net{port}', self.data_mac(node, port), 8 + idx, driver=nic_driver)
                command.extend(['-netdev', f'socket,id=net{port},connect=127.0.0.1:{listener}', '-device', dev])
            public = self.public_ports(slot)
            internal = self.internal_ports(slot)
            forwards = [(public['ssh'], internal['ssh']), (public['http'], internal['http']), (public['https'], internal['https'])]
            rules = ','.join([
                f"hostfwd=tcp:127.0.0.1:{internal['ssh']}-:22",
                f"hostfwd=tcp:127.0.0.1:{internal['http']}-:80",
                f"hostfwd=tcp:127.0.0.1:{internal['https']}-:443",
            ])
            command.extend([
                '-netdev', f'user,id=netmgmt,{rules}',
                '-device', self.nic('nicmgmt', 'netmgmt', self.mac(slot, node.get('management', MAX_PORTS + 1)), 24, driver=nic_driver),
            ])
            with self.lock:
                if run.cancelled.is_set():
                    return
                with self.path(slot, 'log').open('wb') as log:
                    process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
                run.process = process
                self.children.add(process)
                run.phase = 'Загрузка ОС'
            self.wait_for(run, lambda: self.path(slot, 'serial').exists(), 30, 'QEMU serial')
            self.wake_carrier.set()
            try:
                self.fabric.call(self.fabric.open_web_ports(slot, self.bind or '0.0.0.0', forwards))
            except OSError:
                pass
            with self.lock:
                if not run.cancelled.is_set():
                    run.status = 'running'
                    handed_off = True
                    return
        except RUNTIME_ERRORS as exc:
            if not run.cancelled.is_set():
                detail = f'{run.phase}: {exc}'
                if process and process.poll() is not None:
                    detail += '\n' + self.path(slot, 'log').read_text(errors='replace')[-1000:]
                run.error = detail
        finally:
            if not handed_off:
                self.finish(slot, run, powerdown=False)

    def boot(self, node, run):
        slot = node['id']
        with self.lock:
            if run.cancelled.is_set():
                run.status = 'stopped'
                return
            run.status = 'starting'
            run.phase = 'Подготовка диска CHR'
        process = None
        handed_off = False
        provisional = self.path(slot, 'pending.qcow2')
        overlay = self.path(slot, 'qcow2')
        ready = self.path(slot, 'ready')
        temporary = self.path(slot, 'ready.tmp')
        try:
            def update_phase(text):
                with self.lock:
                    if not run.cancelled.is_set():
                        run.phase = text

            if run.cancelled.is_set():
                return
            if not ready.exists() and temporary.is_file() and overlay.is_file():
                temporary.replace(ready)
            if ready.exists():
                if not overlay.is_file():
                    raise RuntimeError('Файл диска уже настроенного CHR отсутствует')
                disk = overlay
                backing = self.backing_path(overlay)
            else:
                # The provisional disk has never been exposed through the UI.
                provisional.unlink(missing_ok=True)
                if overlay.exists():
                    raise RuntimeError(f'В run/ найден диск {overlay.name} без маркера готовности')
                disk = provisional
                backing = None
            resolved_image_id = node.get('image')
            if disk == provisional or backing is not None:
                image, resolved_image_id = self.select_image(resolved_image_id, progress_cb=update_phase)
                with self.lock:
                    if run.cancelled.is_set():
                        return
                    if node.get('image') != resolved_image_id:
                        nodes = [{**item, 'image': resolved_image_id} if item['id'] == slot else item
                                 for item in self.graph['nodes']]
                        self.commit({**self.graph, 'nodes': nodes})
                    run.phase = 'Подготовка диска CHR'
            if backing is not None:
                self.check_backing(overlay, image, backing)
            if disk == provisional:
                subprocess.run(['qemu-img', 'create', '-q', '-f', 'qcow2', '-F', 'raw',
                                '-b', str(image), str(disk)], check=True, timeout=30)

            for kind in ('serial', 'qmp'):
                self.path(slot, kind).unlink(missing_ok=True)
            hardware = self.path(slot, 'hardware.json')
            configured = json.loads(hardware.read_text()) if hardware.is_file() else None
            fresh = not ready.exists()
            # On large CHRs, RouterOS can skip a virtio NIC even with the dummy PCI slot.
            default_driver = 'e1000' if fresh and len(node['ports']) > 27 else 'virtio-net-pci'
            nic_driver = (configured or {}).get('nicDriver', default_driver)
            ram, cpus = router_resources(node)
            ports = self.fabric.call(self.fabric.listen(slot, node['ports']))
            command = [
                'qemu-system-x86_64', '-name', node['name'], '-machine', 'pc,accel=kvm:tcg', '-cpu', 'max',
                '-smp', str(cpus), '-m', str(ram), '-display', 'none', '-monitor', 'none',
                '-qmp', f'unix:{self.path(slot, "qmp")},server=on,wait=off',
                '-serial', f'unix:{self.path(slot, "serial")},server=on,wait=off',
                '-drive', f'file={disk},format=qcow2,if=ide', '-boot', 'order=c',
                '-object', 'rng-random,id=lab-rng,filename=/dev/urandom',
                '-device', 'virtio-rng-pci,rng=lab-rng,addr=0x03',
            ]
            if len(node['ports']) > 15:
                command.extend(['-device', 'pci-bridge,id=br1,chassis_nr=1,bus=pci.0,addr=0x19'])
            if len(node['ports']) > 45:
                command.extend(['-device', 'pci-bridge,id=br2,chassis_nr=2,bus=pci.0,addr=0x1a'])
            for idx, (port, listener) in enumerate(zip(node['ports'], ports), start=1):
                if idx <= 15:
                    bus_addr = 8 + idx
                    dev = self.nic(f'nic{port}', f'net{port}', self.data_mac(node, port), bus_addr, driver=nic_driver)
                elif idx <= 45:
                    if idx == 17:
                        # RouterOS CHR 7.26rc2 drops the 18th enumerated PCI NIC; place a sacrificial dummy at #18.
                        command.extend([
                            '-netdev', 'user,id=netdum18,restrict=on',
                            '-device', self.nic('nicdum18', 'netdum18', f'52:54:00:fe:{slot:02x}:ee', 2,
                                                driver=nic_driver, bus='br1'),
                        ])
                    bus_addr = (idx - 15) if idx < 17 else (idx - 14)
                    dev = self.nic(f'nic{port}', f'net{port}', self.data_mac(node, port), bus_addr,
                                   driver=nic_driver, bus='br1')
                else:
                    bus_addr = idx - 45
                    dev = self.nic(f'nic{port}', f'net{port}', self.data_mac(node, port), bus_addr,
                                   driver=nic_driver, bus='br2')
                command.extend(['-netdev', f'socket,id=net{port},connect=127.0.0.1:{listener}',
                                '-device', dev])
            rules, forwards = self.forward_options(slot)
            command.extend([
                '-netdev', f'user,id=netmgmt,restrict=on,net=10.77.0.0/24,{rules}',
                '-device', self.nic('nicmgmt', 'netmgmt', self.mac(slot, node['management']), 24, driver=nic_driver),
            ])
            with self.lock:
                if run.cancelled.is_set():
                    return
                with self.path(slot, 'log').open('wb') as log:
                    process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
                run.process = process
                self.children.add(process)
                run.phase = 'Загрузка RouterOS'
            self.wait_for(run, lambda: self.path(slot, 'serial').exists(), 30, 'QEMU serial')
            self.wake_carrier.set()

            wanted = {
                'ports': node['ports'],
                'portNames': node.get('portNames') or {},
                'management': node['management'],
                'services': SERVICES_VERSION,
                'image': resolved_image_id,
                'nicDriver': nic_driver,
            }
            script = node.get('script', '')
            if fresh or configured != wanted or script.strip() or nic_driver == 'e1000':
                password = secrets.token_hex(12) if fresh else ready.read_text().strip()
                current_password = '' if fresh else password
                with self.lock:
                    run.phase = 'Настройка портов и служб RouterOS'
                try:
                    with RouterConsole(self.path(slot, 'serial'), current_password) as console:
                        if run.cancelled.is_set():
                            return
                        ports_changed = (
                            fresh or not configured
                            or configured.get('ports') != wanted['ports']
                            or configured.get('portNames', {}) != wanted['portNames']
                            or configured.get('management') != wanted['management']
                        )
                        if ports_changed:
                            data_ports = {port: self.data_mac(node, port) for port in node['ports']}
                            management_mac = self.mac(slot, node['management'])
                            console.configure_ports(data_ports, management_mac, node.get('portNames'))
                        elif nic_driver == 'e1000':
                            console.wait_for_nics(len(node['ports']) + 1)
                        if fresh:
                            config = ASSET / 'configs' / node['config'] if node.get('config') else None
                            console.provision(node['name'], config, password, ports=len(node['ports']))
                            with self.lock:
                                if run.cancelled.is_set():
                                    return
                                temporary.write_text(password + '\n')
                                provisional.replace(overlay)
                                temporary.replace(ready)
                        elif ports_changed or (configured or {}).get('services') != SERVICES_VERSION:
                            console.enable_management()
                        if fresh or configured != wanted:
                            write_json(hardware, wanted)
                        if script.strip():
                            with self.lock:
                                run.phase = 'Выполнение скрипта запуска'
                            try:
                                port = self.internal_ports(slot)['ssh']
                                self.wait_for(run, lambda: self.probe(port, 'ssh', host='127.0.0.1', timeout=2),
                                              15, 'RouterOS SSH')
                                with tempfile.TemporaryDirectory(dir=self.state, prefix='.startup-') as scratch:
                                    source = Path(scratch) / 'lab-start.rsc'
                                    source.write_text(script if script.endswith('\n') else script + '\n', encoding='utf-8')
                                    self.upload_router_file(slot, 'admin', password, source)
                                    console.import_uploaded_script(source.name)
                            except (OSError, RuntimeError, RequestError, subprocess.SubprocessError) as exc:
                                run.script_error = f'Скрипт запуска не выполнен: {exc}'
                except (OSError, RuntimeError) as exc:
                    sanitized = str(exc).replace(password, '***')
                    run.management_error = f'{run.phase}: {sanitized}'
                    run.webfig_disabled = True
                    print(f'{node["name"]}: {run.management_error}', flush=True)

            if process.poll() is not None:
                raise RuntimeError(f'Процесс QEMU завершился с кодом {process.returncode}')
            if ready.is_file() and not run.management_error:
                with self.lock:
                    run.phase = 'Проверка служб RouterOS'
                internal = self.internal_ports(slot)
                try:
                    self.wait_for(run, lambda: (
                        self.probe(internal['ssh'], 'ssh', host='127.0.0.1', timeout=2)
                        or self.probe(internal['http'], 'http', host='127.0.0.1', timeout=2)
                    ), 90, 'SSH или WebFig')
                except RuntimeError as exc:
                    if run.cancelled.is_set() or process.poll() is not None:
                        raise
                    run.management_error = str(exc)
            try:
                self.fabric.call(self.fabric.open_web_ports(slot, self.bind or '0.0.0.0', forwards))
            except OSError as exc:
                run.management_error = f'Не удалось открыть TCP-порты управления: {exc}'
                run.webfig_disabled = True
            with self.lock:
                if not run.cancelled.is_set():
                    # CHR remains usable through its serial console if a web service is unavailable.
                    run.status = 'running'
                    handed_off = True
                    return
        except RUNTIME_ERRORS as exc:
            if not run.cancelled.is_set():
                detail = f'{run.phase}: {exc}'
                if process and process.poll() is not None:
                    detail += '\n' + self.path(slot, 'log').read_text(errors='replace')[-1000:]
                run.error = detail
                print(f'{node["name"]}: {detail}', flush=True)
        finally:
            if not handed_off:
                self.finish(slot, run)

    @staticmethod
    def backing_path(overlay):
        result = subprocess.run(['qemu-img', 'info', '--output=json', str(overlay)],
                                capture_output=True, check=True, timeout=15)
        info = json.loads(result.stdout)
        if 'backing-filename' in info:
            return Path(info.get('full-backing-filename') or (overlay.parent / info['backing-filename']))
        return None

    def check_backing(self, overlay, image, backing):
        if backing.name != image.name:
            raise RuntimeError(
                f'Диск роутера привязан к образу {backing.name}, а выбран {image.name}. '
                'Используйте смену прошивки с пересозданием диска.'
            )
        if backing.resolve() != image.resolve():
            subprocess.run(['qemu-img', 'rebase', '-u', '-F', 'raw', '-b', str(image), str(overlay)],
                           check=True, timeout=15)

    @staticmethod
    def mac(slot, port):
        return f'52:54:00:00:{slot:02x}:{port:02x}'

    def data_mac(self, node, port):
        index = 128 + port if port == node['management'] else port
        return self.mac(node['id'], index)

    @staticmethod
    def nic(name, network, mac, address, *, driver, bus='pci.0'):
        return f'{driver},id={name},netdev={network},mac={mac},bus={bus},addr=0x{address:x},romfile='

    def wait_for(self, run, predicate, timeout, description):
        deadline = time.monotonic() + timeout
        while not run.cancelled.is_set() and time.monotonic() < deadline:
            if run.process.poll() is not None:
                raise RuntimeError(f'QEMU завершился с кодом {run.process.returncode}')
            if predicate():
                return
            run.cancelled.wait(0.5)
        raise RuntimeError(f'Не удалось дождаться {description}')

    def probe(self, port, protocol, *, host=None, timeout=6):
        if host is None:
            host = self.bind if self.bind and self.bind != '0.0.0.0' else '127.0.0.1'
        try:
            with socket.create_connection((host, port), timeout=timeout) as conn:
                # A forwarding listener accepts TCP even before RouterOS is ready.
                if protocol == 'ssh':
                    return conn.recv(32).startswith(b'SSH-')
                if protocol == 'http':
                    conn.sendall(b'GET / HTTP/1.0\r\n\r\n')
                    return conn.recv(32).startswith(b'HTTP/')
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                context.check_hostname = False
                context.verify_mode = ssl.CERT_NONE
                with context.wrap_socket(conn, server_hostname='router') as tls:
                    tls.sendall(b'GET / HTTP/1.0\r\n\r\n')
                    return tls.recv(32).startswith(b'HTTP/')
        except OSError:
            return False

    def stop(self, slot=None):
        with self.lock:
            if slot is not None:
                self.lookup(slot)
            targets = self.runs.items() if slot is None else [(slot, self.runs.get(slot))]
            for key, run in targets:
                if run is None or self.status(key) in ('stopped', 'error', 'stopping'):
                    continue
                status = run.status
                run.status = 'stopping'
                run.cancelled.set()
                if status == 'running':
                    thread = threading.Thread(target=self.finish, args=(key, run, True), daemon=True)
                    thread.start()
                elif run.process and run.process.poll() is None:
                    run.process.terminate()
            self.wake_carrier.set()

    def finish(self, slot, run, powerdown=False):
        if run.console:
            run.console.close()
        process = run.process
        try:
            if run.pc:
                run.pc.close()
            if process and process.poll() is None and powerdown and run.kind == 'router':
                try:
                    qmp(self.path(slot, 'qmp'), 'system_powerdown')
                    process.wait(timeout=4)
                except RUNTIME_ERRORS:
                    pass
            if process and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        finally:
            self.fabric.call(self.fabric.close_ports(slot))
            with self.lock:
                self.children.discard(process)
                run.process = None
                run.status = 'stopped' if run.cancelled.is_set() else 'error'
            self.wake_carrier.set()

    def close(self):
        self.closing.set()
        self.wake_carrier.set()
        self.stop()
        self.work.shutdown(wait=True)
        for process in list(self.children):
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        for _ in range(100):
            with self.lock:
                if not self.children:
                    break
            time.sleep(0.05)
        self.carrier.join(timeout=5)
        self.monitor.join(timeout=5)
        self.probes.shutdown(wait=True, cancel_futures=True)
        self.gateway.stop()
        self.fabric.close()
        self.instance.close()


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
        if method == 'GET':
            if path in ('/api/credentials',) or path.endswith('/pcap') or path.endswith('/packets'):
                return 'operator'
            return 'viewer'
        # Mutating endpoints
        if path in ('/api/ai/chat', '/api/auth/password', '/api/auth/token', '/api/workspace/clone-from-shared') or path.startswith('/api/shares'):
            return 'viewer'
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
                    lab.restore(file)
                self.json_reply(lab.snapshot())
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
                self.read_json()
                lab.load_configuration(identifier, folder)
                self.json_reply(lab.snapshot())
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
            lab.images.delete_image(img_match[1], used_images=lab.used_images())
            self.json_reply(lab.images.list_state(used_images=lab.used_images()))
            return
        raise RequestError('Операция с прошивками не найдена', 404)

    def mcp_api_request(self, lab, path, method):
        if method != 'GET' and self.headers.get('Sec-Fetch-Site') == 'cross-site':
            raise RequestError('Запрос с другого сайта отклонён', 403)
        if path == '/api/mcp' and method == 'GET':
            cfg = lab.mcp.get_config()
            gw_tools = lab.gateway.list_tools() if lab.gateway.ready else []
            self.json_reply({
                **cfg,
                'gatewayReady': lab.gateway.ready,
                'gatewayToolsCount': len(gw_tools),
                'gatewayDashboardUrl': '/gateway/dashboard' if lab.gateway.ready else None,
            })
            return
        if path == '/api/mcp' and method == 'PATCH':
            data = self.read_json()
            try:
                cfg = lab.mcp.update_config(enabled=data.get('enabled'), require_auth=data.get('require_auth'))
            except ValueError as exc:
                raise RequestError(str(exc)) from exc
            self.json_reply(cfg)
            return
        if path == '/api/mcp/token' and method == 'POST':
            self.read_json()
            self.json_reply(lab.mcp.regenerate_token())
            return
        raise RequestError('Операция MCP не найдена', 404)

    def mcp_protocol_request(self, lab, path, method):
        query = parse_qs(urlsplit(self.path).query)
        ok, code, err = lab.mcp.is_authorized(self.headers, query)
        if not ok:
            user, _, _ = lab.auth.authenticate_request(self.headers)
            if user and lab.auth.has_min_role(user, 'engineer'):
                ok = True
        if not ok:
            self.json_reply({'error': err}, code)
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
            reply = lab.mcp.handle_rpc(payload)
            if reply is None:
                self.send_response(202)
                self.end_headers()
            else:
                self.json_reply(reply, 200)
            return
        if path == '/mcp/sse' and method == 'GET':
            session_id, msg_queue = lab.mcp.open_sse_session()
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream; charset=utf-8')
            self.send_header('Cache-Control', 'no-cache')
            self.send_header('Connection', 'keep-alive')
            self.end_headers()
            try:
                endpoint = f'/mcp/messages?sessionId={session_id}'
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
            status = lab.mcp.post_sse_message(session_id, payload)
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
                '/favicon.svg': 'favicon.svg', '/vendor/xterm.js': 'vendor/xterm.js',
                '/vendor/xterm.css': 'vendor/xterm.css',
            }
            if method == 'GET' and path in static_files:
                file = ASSET / 'ui' / static_files[path]
                self.reply(file.read_bytes(), mimetypes.guess_type(file)[0])
                return
            if method == 'GET' and path == '/api/health':
                self.json_reply({'ok': True, 'setupRequired': not lab.auth.has_users()})
                return
            # Public guest share link endpoints (no login required)
            share_m = re.fullmatch(r'/api/share/([A-Za-z0-9_-]{8,64})(?:/(comments))?', path)
            if share_m:
                stoken = share_m[1]
                if method == 'GET' and share_m[2] is None:
                    self.json_reply(lab.ws.get_shared_view(stoken, lab.graph))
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
                lab.ws.get_shared_view(stoken, lab.graph)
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
            is_personal = (scope == 'personal')
            if is_personal and path.startswith(('/api/lab', '/api/nodes', '/api/links', '/api/notes', '/api/groups', '/api/design/')):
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
                    view = lab.ws.get_shared_view(stoken, lab.graph)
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

            if path == '/api/workspace/clone-from-shared' and method == 'POST':
                self.read_json(allow_empty=True)
                lab.ws.clone_from_shared(current_user['id'], lab.graph)
                self.json_reply(lab.ws.snapshot_user_graph(current_user['id']))
                return

            # Personal workspace graph dispatch (isolated per user)
            if is_personal:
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
                    self.json_reply(generate_node_cli(lab.ws.get_user_graph(uid), int(pgen[1])))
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
            if path == '/api/ai/chat' and method == 'POST':
                data = self.read_json(limit=256 * 1024)
                try:
                    res = lab.ai.chat(data.get('messages'), user_role=current_user['role'])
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
                self.mcp_api_request(lab, path, method)
                return
            if path == '/api/lab/archive' or path == '/api/configurations' or path.startswith('/api/configurations/'):
                self.archive_request(lab, path, method)
                return
            if method == 'GET':
                if path == '/api/lab':
                    self.json_reply(lab.snapshot())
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
                    try:
                        res = generate_node_cli(lab.graph, int(gen_match[1]))
                    except ValueError as exc:
                        raise RequestError(str(exc), 404) from exc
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
                self.json_reply({'note': lab.add_note(data), **lab.snapshot()})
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
            self.json_reply(lab.snapshot())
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

    def log_message(self, fmt, *args):
        if not self.path.endswith('/console') and not (self.path.startswith(('/api/lab', '/api/images')) and self.command == 'GET'):
            super().log_message(fmt, *args)


def initial_web_settings(legacy_path, default_bind):
    settings = {'bind': default_bind, 'port': 8088, 'preset': 'empty'}
    if legacy_path is None:
        return settings
    try:
        lines = legacy_path.read_text(encoding='utf-8').splitlines()
    except FileNotFoundError:
        return settings
    for line in lines:
        key, _, value = line.partition('=')
        value = value.strip().strip('"\'')
        if key.strip() == 'LAB_WEB_BIND' and value:
            settings['bind'] = str(ipaddress.IPv4Address(value))
        elif key.strip() == 'LAB_WEB_PORT' and value:
            settings['port'] = int(value)
    return settings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bind', type=ipaddress.IPv4Address, help='IPv4 address for the UI and WebFig forwarding')
    parser.add_argument('--port', type=int, help='HTTP port')
    parser.add_argument('--state', type=Path, default=Path.home() / '.local/share/mikrotik-lab-web')
    parser.add_argument('--image', type=Path, help='Official CHR 7.25.2 raw disk or ZIP')
    parser.add_argument('--configure', action='store_true', help='Save and print settings without starting the lab')
    parser.add_argument('--gateway-port', type=int, help='Loopback port for the bundled Gateway')
    parser.add_argument('--default-bind', type=ipaddress.IPv4Address, default=ipaddress.IPv4Address('127.0.0.1'))
    parser.add_argument('--topology', choices=('empty', 'enterprise'), help='Preset for an uninitialized topology')
    parser.add_argument('--legacy-web-settings', type=Path, help='Import the former systemd settings on first run')
    parser.add_argument('--reset-admin', nargs=2, metavar=('USER', 'PASSWORD'), help='Create or reset an admin account and exit')
    args = parser.parse_args()
    os.umask(0o077)
    state = args.state.resolve()
    try:
        store = LabStore(state)
        if args.reset_admin:
            auth = AuthManager(store)
            pub = auth.reset_admin_cli(args.reset_admin[0], args.reset_admin[1])
            print(f'Admin account ready: {pub["username"]} ({pub["role"]})')
            return
        store.seed('web', lambda: initial_web_settings(args.legacy_web_settings, str(args.default_bind)))
        with store.transaction() as db:
            db.execute('BEGIN IMMEDIATE')
            config = store.read(db, 'web')
            overrides = {'bind': str(args.bind) if args.bind else None, 'port': args.port,
                         'gateway_port': args.gateway_port, 'preset': args.topology}
            config.update({key: value for key, value in overrides.items() if value is not None})
            min_port = 1 if args.configure else 0
            if not min_port <= config['port'] <= 65535 or not 1 <= config.get('gateway_port', 8089) <= 65535:
                raise ValueError('Invalid TCP port')
            if any(value is not None for value in overrides.values()) and args.port != 0:
                store.write(db, 'web', config)
        if args.configure:
            print(config['bind'], config['port'], config['preset'])
            return
        server = ThreadingHTTPServer((config['bind'], config['port']), Handler)
        try:
            server.lab = Lab(state, config['bind'], args.image.resolve() if args.image else None)
        except Exception:
            server.server_close()
            raise
    except RUNTIME_ERRORS as exc:
        parser.exit(1, f'{exc}\n')

    def terminate(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, terminate)
    print(f'MikroTik Lab Web: http://{config["bind"]}:{server.server_port}/', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        server.lab.close()


if __name__ == '__main__':
    main()
