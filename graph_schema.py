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
from template_store import TEMPLATE_NAME
from racks import MAX_RACK_UNITS, is_rack, validate_rack_metadata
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


def archive_graph(data, templates=None):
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
            design_data = {key: value for key, value in source.items() if key not in ('rackId', 'rackUnit', 'rackHeight')}
            design_fields = validate_design_node_fields(design_data, node['ports'])
        except ValueError as exc:
            raise ArchiveError(str(exc)) from exc
        for dk, dv in design_fields.items():
            if dv is not None:
                node[dk] = dv
        for key in ('rackUnit', 'rackHeight'):
            value = source.get(key)
            if value in (None, ''):
                continue
            if type(value) is not int or not 1 <= value <= MAX_RACK_UNITS:
                raise ArchiveError(f'Поле {key} должно быть от 1 до {MAX_RACK_UNITS}U')
            node[key] = value
        if 'rackId' in source:
            rack_id = source['rackId']
            node['rackId'] = rack_id if isinstance(rack_id, str) else None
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
                if (not isinstance(config, str) or not TEMPLATE_NAME.fullmatch(config)
                        or (templates is not None and config not in templates)):
                    raise ArchiveError(f'Архив ссылается на недоступный шаблон RouterOS {config}')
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
        if type(grp.get('rackUnits')) is int and 1 <= grp['rackUnits'] <= MAX_RACK_UNITS:
            item['rackUnits'] = grp['rackUnits']
        if grp.get('kind') in ('submap', 'rack', 'building'):
            item['kind'] = grp['kind']
        if is_rack(item):
            try:
                metadata = {key: grp[key] for key in ('location', 'depthMm', 'powerBudgetW') if key in grp}
                item.update(validate_rack_metadata(metadata))
            except ValueError as exc:
                raise ArchiveError(str(exc)) from exc
        group_ids.add(gid)
        groups.append(item)
    rack_ids = {group['id'] for group in groups if is_rack(group)}
    for node in nodes.values():
        if 'groupId' in node and node['groupId'] not in group_ids:
            node.pop('groupId', None)
        if 'rackId' in node and node['rackId'] not in rack_ids:
            node['rackId'] = None
            node.pop('rackUnit', None)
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


