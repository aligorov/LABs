"""Run and connect virtual MikroTik RouterOS CHR & multi-vendor QEMU nodes in a web topology."""

import argparse
import base64
import binascii
import errno
from concurrent.futures import ThreadPoolExecutor
import fcntl
from getpass import getpass
import hashlib
from http.server import ThreadingHTTPServer
import ipaddress
import json
import os
from pathlib import Path
import queue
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
from zipfile import BadZipFile, ZipFile

from ai_agent import AiAssistant
from archive_store import (
    MAX_ARCHIVE,
    MAX_GRAPH,
    RESTORE,
    ArchiveError,
    LegacyArchive,
    configuration_name,
    create_archive,
    describe,
    read_json as archive_json,
    recover_restore,
    stage_archive,
    sync_directory,
)
from auth_notify import AuthError, AuthManager, NotificationManager
from config_export import (
    add_note,
    clone_lab_group,
    compare_node_configs,
    delete_note,
    edit_note,
    export_all_configs,
    export_node_config,
    export_node_production_config,
    list_node_snapshots,
    manage_node_snapshot,
)
from design_catalog import DESIGN_MODELS
from design_engine import (generate_node_cli, is_switch, new_link, patch_routes, resolve_model_profile,
                           validate_design_link_fields, validate_design_node_fields, wired_endpoints)
from fabric import PC_NETWORK, Fabric, TestPc
from gateway_bridge import GatewayBridge
from graph_schema import (
    ASSET,
    FOLDER_NAME,
    KINDS,
    MAX_COMMENT,
    MAX_COORD,
    MAX_DEVICES,
    MAX_FOLDER_DEPTH,
    MAX_JSON,
    MAX_PORTS,
    MAX_SCRIPT,
    MAX_SETTINGS_JSON,
    MAX_SLOTS,
    NAME,
    PORT_NAME_RE,
    RUNTIME_ERRORS,
    SERVICES_VERSION,
    SINGLE_PORT,
    STARTABLE,
    VALID_CPUS,
    VALID_RAM,
    RequestError,
    RouterRun,
    archive_graph,
    normalize_ports,
    pc_network,
    router_resources,
    valid_ports,
    validate_comment,
    validate_script,
    write_json,
)
from http_handler import Handler
from images import IMAGE_ID_RE, ImageError, ImageManager, detect_disk_format
from lab_store import LabStore, legacy_json
from mcp_server import McpServer, run_password_ssh
from models_catalog import MIKROTIK_MODELS, VENDOR_MODELS
from racks import detach_rack_nodes, is_rack, mutate_racks, preserve_rack_position, rack_inventory
from real_network import RealNetworkManager
from routeros import RouterConsole, qmp
from runtime_store import commit_disks, recover_disks
from serial_console import SerialSession
from template_store import KEY as TEMPLATE_KEY, TEMPLATE_NAME, import_templates
from workspaces_share import WorkspaceShareManager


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
            self.instance.close()
            raise RuntimeError('This lab state is already open by another server') from exc

        self.store = LabStore(state)
        self.build = legacy_json(ASSET / 'build.json', {})
        recover_restore(state, self.store.get('restore_id'))
        self.runtime.mkdir(mode=0o700, exist_ok=True)
        recover_disks(state, self.store.get('disk_commit'))
        self.catalog = state / 'configurations'
        self.catalog.mkdir(mode=0o700, exist_ok=True)
        self.catalog_lock = threading.Lock()
        self.lock = threading.RLock()
        self.image_lock = threading.Lock()
        self.templates = import_templates(self.store, ASSET / 'configs')
        self.images = ImageManager(state, image, store=self.store)
        self.gateway = GatewayBridge(ASSET, state, store=self.store)
        self.notifier = NotificationManager(self.store)
        self.auth = AuthManager(self.store, notifier=self.notifier)
        self.ws = WorkspaceShareManager(self.store, notifier=self.notifier)
        self.real = RealNetworkManager(self.store, notifier=self.notifier)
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
                return archive_graph(json.loads(seed.read_text(encoding='utf-8')), self.templates)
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
                'vlans': link.get('vlans'),
            }
            for link in self.graph['links']
        }
        switches = {n['id']: n['ports'] for n in self.graph['nodes'] if is_switch(n)}
        switch_port_plans = {
            (n['id'], int(port)): plan
            for n in self.graph['nodes'] if n['id'] in switches
            for port, plan in (n.get('portPlan') or {}).items()
        }
        clouds = {node['id']: self.path(node['id'], 'qmp') for node in self.graph['nodes'] if node.get('kind') == 'nat'}
        self.fabric.call(self.fabric.patch(links, switches, clouds, link_meta=link_meta,
                                           switch_port_plans=switch_port_plans, routes=patch_routes(self.graph['nodes'])))

    def set_ui_mode(self, mode):
        if mode not in ('lab', 'design'):
            raise RequestError('Режим должен быть lab или design')
        with self.lock:
            self.commit({**self.graph, 'uiMode': mode})

    def update_link_meta(self, link_id, data, *, include_state=False):
        with self.lock:
            links = self.graph['links']
            found = False
            new_links = []
            try:
                updates = validate_design_link_fields(data, include_state=include_state)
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
            if 'disabled' in updates or 'vlans' in updates:
                self.patch_fabric()
                self.wake_carrier.set()
            return updated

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
                attached = slots | {node['id'] for node in self.graph['nodes'] if is_switch(node)}
                attached.update(slot for slot, status in nat.items() if status == 'running')
                wired = wired_endpoints(self.graph['nodes'], self.graph['links'], attached)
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

    def commit(self, graph, *, retire_slots=()):
        if retire_slots:
            commit_disks(self.state, self.store, graph, retire_slots)
        else:
            self.store.set('topology', graph)
        self.graph = graph

    def allocate_slots(self, count):
        """Prefer fresh IDs, then recycle free slots after the high-water mark."""
        start = self.graph['next_id']
        used = {node['id'] for node in self.graph['nodes']} | set(self.runs)
        if count < 0 or len(self.graph['nodes']) + count > MAX_DEVICES:
            raise RequestError('Достигнут предел размера этого стенда')
        candidates = [*range(start, MAX_SLOTS + 1), *range(1, start)]
        slots = [slot for slot in candidates if slot not in used][:count]
        if len(slots) != count:
            raise RequestError('Недостаточно свободных слотов', 409)
        return slots, max(start, max(slots, default=0) + 1)

    def rack_view(self, request=None):
        with self.lock:
            if request is None:
                return rack_inventory(self.graph)
            graph, selected = mutate_racks(self.graph, request)
            inventory = rack_inventory(graph)
            self.commit(graph)
            return {**inventory, 'selectedRackId': selected, 'snapshot': self.snapshot(include_scripts=False)}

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
            raise RequestError('Остановите CHR, виртуальные машины и тестовые ПК перед сохранением или загрузкой стенда', 409)

    def archive(self, destination, name):
        with self.lock:
            self.require_stopped()
            return create_archive(destination, self.graph, self.runtime, name, self.templates)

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

    def load_configuration(self, identifier, folder='', *, allow_legacy=False):
        try:
            file = self.configuration_path(identifier, folder).open('rb')
        except FileNotFoundError as exc:
            raise RequestError('Конфигурация не найдена', 404) from exc
        with file:
            self.restore(file, allow_legacy=allow_legacy)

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

    def restore(self, file, *, allow_legacy=False, expected_graph=None):
        with self.lock:
            self.require_stopped()
            if expected_graph is not None and self.graph is not expected_graph:
                raise RequestError('Стенд изменился во время загрузки архива. Повторите загрузку.', 409)
            original_graph = self.graph
            staged_templates = self.templates.copy()
        with tempfile.TemporaryDirectory(dir=self.state, prefix='.import-') as scratch:
            workspace = Path(scratch)
            try:
                graph = stage_archive(file, workspace, archive_graph, allow_legacy=allow_legacy,
                                      templates=staged_templates)
            except LegacyArchive as exc:
                raise RequestError(str(exc), 409) from exc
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
                if self.graph is not original_graph:
                    raise RequestError('Стенд изменился за время проверки архива. Повторите загрузку.', 409)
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
                        self.store.write(db, TEMPLATE_KEY, staged_templates)
                except Exception:
                    try:
                        self.fabric.call(self.fabric.patch([], {}, {}))
                    finally:
                        recover_restore(self.state, previous_restore_id)
                        self.graph = previous
                    self.patch_fabric()
                    raise
                self.templates = staged_templates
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
            (slot,), next_id = self.allocate_slots(1)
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
            if 'script' in data:
                if kind != 'router':
                    raise RequestError('Скрипт запуска доступен только для CHR')
                node['script'] = validate_script(data['script'])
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
                    self.images.get_image_path(img_id, kind=kind)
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
                node['ram'] = data['ram'] if data.get('ram') in VALID_RAM else profile.get('defaultRam', 512)
                node['cpus'] = data['cpus'] if data.get('cpus') in VALID_CPUS else profile.get('defaultCpus', 1)
                requested_img = data.get('image')
                if isinstance(requested_img, str) and requested_img.strip():
                    img_id = requested_img.strip()
                    self.images.get_image_path(img_id, kind=kind)
                    node['image'] = img_id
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
            if kind == 'pc':
                node['network'] = PC_NETWORK.copy()
            self.commit({**self.graph, 'nodes': [*nodes, node], 'next_id': next_id}, retire_slots=[slot])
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
                if node.get('kind') == 'pc' and len(ports) > 4:
                    raise RequestError('Выберите от 1 до 4 портов для тестового ПК')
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
                if 'scriptRevision' in data and data['scriptRevision'] != self.script_state(slot)['revision']:
                    raise RequestError('Скрипт изменился. Скопируйте правки и откройте редактор заново.', 409)
                if data.get('generated') is True and generate_node_cli(self.graph, slot)['config'] != data['script']:
                    raise RequestError('Изменились параметры проекта. Заново сгенерируйте конфигурацию.', 409)
                updated['script'] = validate_script(data['script'])
            if 'image' in data:
                if node.get('kind', 'router') not in ('router', 'qemu'):
                    raise RequestError('Выбор образа доступен только для CHR и QEMU')
                if self.status(slot) not in ('stopped', 'error'):
                    raise RequestError('Остановите устройство перед сменой образа', 409)
                img_id = data['image']
                if img_id and img_id != node.get('image'):
                    self.images.get_image_path(img_id, kind=node.get('kind', 'router'))
                if img_id != node.get('image'):
                    overlay = self.path(slot, 'qcow2')
                    if overlay.exists() and data.get('recreateDisk') is not True:
                        raise RequestError('У этого устройства уже создан диск. Подтвердите пересоздание диска для смены образа.', 409)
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
                updated = preserve_rack_position(updated, self.graph.get('groups', []))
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
                design_data = data
                if 'ports' in data and node.get('patchPairs'):
                    design_data = {'patchPairs': node['patchPairs'], **data}
                design_fields = validate_design_node_fields(design_data, updated['ports'])
            except ValueError as exc:
                raise RequestError(str(exc)) from exc
            for dk, dv in design_fields.items():
                if dv is None:
                    updated.pop(dk, None)
                else:
                    updated[dk] = dv
            nodes = [updated if item['id'] == slot else item for item in self.graph['nodes']]
            changed_image = updated.get('image') != node.get('image')
            self.commit({**self.graph, 'nodes': nodes}, retire_slots=[slot] if changed_image else ())
            if node.get('kind') in ('switch', 'device') and {'ports', 'portPlan', 'patchPairs', 'model'} & data.keys():
                self.patch_fabric()
                self.wake_carrier.set()

    def delete_nodes(self, slots):
        with self.lock:
            selected = {node['id'] for node in self.lookup_selection(slots)}
            if any(self.status(slot) not in ('stopped', 'error') for slot in selected):
                raise RequestError('Сначала остановите устройства перед удалением', 409)
            nodes = [node for node in self.graph['nodes'] if node['id'] not in selected]
            links = [link for link in self.graph['links']
                     if link['a'][0] not in selected and link['b'][0] not in selected]
            self.commit({**self.graph, 'nodes': nodes, 'links': links}, retire_slots=selected)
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
            grp = {'id': gid, 'name': name, 'comment': comment, 'x': x, 'y': y, 'kind': 'submap'}
            if parent_gid:
                grp['parentGroupId'] = parent_gid
            nodes = [{**preserve_rack_position(n, groups), 'groupId': gid} if n['id'] in selected else n
                     for n in self.graph['nodes']]
            graph = {**self.graph, 'groups': [*groups, grp], 'nodes': nodes}
            if 'rackUnits' in data or data.get('kind') == 'rack':
                try:
                    graph, _ = mutate_racks(graph, {**data, 'action': 'create', 'groupId': gid})
                except ValueError as exc:
                    raise RequestError(str(exc)) from exc
                grp = graph['groups'][-1]
            self.commit(graph)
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
            was_rack = is_rack(grp)
            if was_rack:
                updated['kind'] = 'rack'
            if 'kind' in data and data['kind'] in ('submap', 'rack', 'building'):
                updated['kind'] = data['kind']
            if 'rackUnits' in data and not is_rack(updated):
                raise RequestError('Ёмкость задаётся только для стойки')
            if 'parentGroupId' in data:
                pg = data['parentGroupId'] or None
                if pg is None:
                    updated.pop('parentGroupId', None)
                else:
                    if pg in self._group_descendants(gid) or not any(g['id'] == pg for g in groups):
                        raise RequestError('Некорректная родительская подкарта (цикл или не найдена)')
                    updated['parentGroupId'] = pg
            nodes = detach_rack_nodes(self.graph, gid) if was_rack and not is_rack(updated) else list(self.graph['nodes'])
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
                nodes = [{**preserve_rack_position(n, groups), 'groupId': gid} if n['id'] in add_set else n for n in nodes]
            if isinstance(data.get('removeNodes'), list):
                rem_set = {i for i in data['removeNodes'] if type(i) is int}
                nodes = [{k: v for k, v in preserve_rack_position(n, groups).items() if k != 'groupId'}
                         if n['id'] in rem_set and n.get('groupId') == gid else n for n in nodes]
            new_groups = [updated if g['id'] == gid else g for g in groups]
            graph = {**self.graph, 'groups': new_groups, 'nodes': nodes}
            if is_rack(updated) and ('rackUnits' in data or not was_rack):
                request = {'action': 'update', 'rackId': gid}
                if 'rackUnits' in data:
                    request['rackUnits'] = data['rackUnits']
                try:
                    graph, _ = mutate_racks(graph, request)
                except ValueError as exc:
                    raise RequestError(str(exc)) from exc
            if was_rack and not is_rack(updated):
                for field in ('rackUnits', 'location', 'depthMm', 'powerBudgetW'):
                    updated.pop(field, None)
            self.commit(graph)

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
            for n in detach_rack_nodes(self.graph, gid):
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
        return clone_lab_group(self, gid, data)

    def add_note(self, data):
        return add_note(self, data)

    def edit_note(self, nid, data):
        return edit_note(self, nid, data)

    def delete_note(self, nid):
        return delete_note(self, nid)

    def update_link(self, data, delete=False):
        with self.lock:
            links = self.graph['links']
            if delete:
                keep = [link for link in links if link['id'] != data]
                if len(keep) == len(links):
                    raise RequestError('Соединение уже удалено', 404)
                links = keep
            else:
                link = new_link(self.graph, data, RequestError)
                links = [*links, link]
            self.commit({**self.graph, 'links': links})
            self.patch_fabric()
            self.wake_carrier.set()
            return None if delete else link

    def status(self, slot):
        run = self.runs.get(slot)
        if not run:
            return 'stopped'
        return run.status

    def script_state(self, slot):
        with self.lock:
            node = self.lookup(slot)
            if node.get('kind', 'router') != 'router':
                raise RequestError('Скрипт запуска доступен только для CHR')
            script = node.get('script', '')
            identity = [self.store.get('restore_id'), slot, node['name'], script]
            revision = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
            return {'script': script, 'revision': revision}

    def guest_graph(self):
        with self.lock:
            snapshot = self.snapshot(include_scripts=False)
            status = {n['id']: n['status'] for n in snapshot['nodes']}
            return {**self.graph, 'links': snapshot['links'], 'nodes': [
                {**node, 'status': status[node['id']]} for node in self.graph['nodes']
            ]}

    def snapshot(self, include_scripts=True):
        with self.lock:
            nodes = []
            nat, captures, link_stats = self.fabric.call(self.fabric.snapshot_status())
            default_img = self.images.default_image_id()
            for node in self.graph['nodes']:
                slot = node['id']
                kind = node.get('kind', 'router')
                if kind not in STARTABLE:
                    status = nat.get(slot, 'error') if kind == 'nat' else ('running' if is_switch(node) else 'passive')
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
                if not include_scripts and 'script' in result:
                    result['hasScript'] = bool(result.pop('script'))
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
                    result['hasDisk'] = bool(run and run.status == 'running') or self.path(slot, 'qcow2').is_file()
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
                    if kind == 'router' and not result.get('image') and default_img:
                        result['effectiveImage'] = default_img
                nodes.append(result)
            attached = {node['id'] for node in nodes if node['status'] == 'running'}
            wired = wired_endpoints(nodes, self.graph['links'], attached)
            links = [{**link, 'linkUp': tuple(link['a']) in wired} for link in self.graph['links']]
            return {'scope': 'shared', 'nodes': nodes, 'links': links, 'groups': list(self.graph.get('groups', [])),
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
        return export_node_config(self, slot)

    def export_production_config(self, slot):
        return export_node_production_config(self, slot)

    def compare_configs(self, slot_a, slot_b):
        return compare_node_configs(self, slot_a, slot_b)

    def export_all(self):
        return export_all_configs(self)

    def list_node_snapshots(self, slot):
        return list_node_snapshots(self, slot)

    def manage_node_snapshot(self, slot, action, name):
        return manage_node_snapshot(self, slot, action, name)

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

    def validate_config_name(self, name):
        if not isinstance(name, str) or not TEMPLATE_NAME.fullmatch(name):
            raise RequestError('Некорректное имя файла шаблона .rsc')
        if name not in self.templates:
            raise RequestError(f'Шаблон {name} отсутствует в каталоге RouterOS', 404)
        return name

    def list_configs(self):
        return [{'name': name, 'size': len(text.encode('utf-8'))} for name, text in sorted(self.templates.items())]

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
        if self.closing.is_set() or not self.gateway.ensure_running():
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
        pending_sync = None
        while not self.closing.wait(1):
            try:
                now = time.monotonic()
                with self.lock:
                    for slot, run in list(self.runs.items()):
                        if run.console and now - run.console.used > 15:
                            try:
                                run.console.close()
                            except OSError:
                                pass
                            run.console = None
                        if (run.kind != 'router' or run.status != 'running' or run.webfig_disabled
                                or getattr(run, 'probing', False) or run.last_probe > now - 6):
                            continue
                        run.last_probe = now
                        run.probing = True
                        self.probes.submit(self.check_management, slot, run)
                if (self.gateway.binary and now - last_gw_sync >= 4.0
                        and (pending_sync is None or pending_sync.done())):
                    last_gw_sync = now
                    if pending_sync is not None and pending_sync.exception():
                        print(f'Gateway sync: {pending_sync.exception()}', flush=True)
                    pending_sync = self.probes.submit(self.sync_gateway)
            except Exception as exc:
                print(f'monitor_management error: {exc}', flush=True)

    def check_management(self, slot, run):
        try:
            ready = {protocol for protocol, port in self.public_ports(slot).items()
                     if protocol in ('http', 'https') and self.probe(port, protocol, timeout=2)}
            with self.lock:
                if self.runs.get(slot) is run and run.status == 'running':
                    run.ports_ready = ready
                    if 'http' in ready:
                        run.management_error = ''
                    else:
                        missing = '/'.join(p.upper() for p in ('http', 'https') if p not in ready)
                        run.management_error = f'WebFig не отвечает по {missing}. Консоль доступна.'
        finally:
            run.probing = False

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
            endpoints = [(listener, self.mac(slot, port)) for port, listener in zip(node['ports'], listen_ports)]
            with self.path(slot, 'log').open('wb') as log:
                pc = TestPc(endpoints, node.get('network', PC_NETWORK), log)
            with self.lock:
                run.pc = pc
                proc = pc.attach(cancelled=run.cancelled.is_set())
                run.process = proc
                self.children.add(proc)
                self.wake_carrier.set()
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
            backing = self.backing_path(overlay) if overlay.is_file() else None
            private_base = self.path(slot, 'base.qcow2')
            if not overlay.is_file() or (backing is not None and backing != private_base):
                if not img_id and profile.get('recommendedFeed'):
                    image_path, img_id = self.images.resolve_vendor_for_boot(profile['recommendedFeed'], progress_cb=update_phase)
                elif img_id:
                    image_path = self.images.get_image_path(img_id, kind='qemu')
                else:
                    raise RuntimeError('Выберите или загрузите .qcow2/.img образ в разделе «Прошивки»')
                with self.lock:
                    if node.get('image') != img_id:
                        nodes = [{**item, 'image': img_id} if item['id'] == slot else item for item in self.graph['nodes']]
                        self.commit({**self.graph, 'nodes': nodes})
                fmt = detect_disk_format(image_path)
                if backing is None:
                    subprocess.run(['qemu-img', 'create', '-q', '-f', 'qcow2', '-F', fmt,
                                    '-b', str(image_path), str(overlay)], check=True, timeout=30)
                else:
                    self.check_backing(overlay, image_path, backing, fmt)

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
            if len(ports) > 15:
                command.extend(['-device', 'pci-bridge,id=br1,chassis_nr=1,bus=pci.0,addr=0x19'])
            if len(ports) > 46:
                command.extend(['-device', 'pci-bridge,id=br2,chassis_nr=2,bus=pci.0,addr=0x1a'])
            for idx, (port, listener) in enumerate(zip(node['ports'], ports), start=1):
                if idx <= 15:
                    bus, address = 'pci.0', 8 + idx
                elif idx <= 46:
                    bus, address = 'br1', idx - 15
                else:
                    bus, address = 'br2', idx - 46
                dev = self.nic(f'nic{port}', f'net{port}', self.data_mac(node, port), address, driver=nic_driver, bus=bus)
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
            if backing == self.path(slot, 'base.qcow2'):
                backing = None  # Archive v2 preserves a private base for named snapshots.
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
                self.check_backing(overlay, image, backing, detect_disk_format(image))
            if disk == provisional:
                subprocess.run(['qemu-img', 'create', '-q', '-f', 'qcow2', '-F', detect_disk_format(image),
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
                            config = self.templates[self.validate_config_name(node['config'])] if node.get('config') else None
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

    def check_backing(self, overlay, image, backing, fmt='raw'):
        if backing.name != image.name:
            raise RuntimeError(
                f'Диск роутера привязан к образу {backing.name}, а выбран {image.name}. '
                'Используйте смену прошивки с пересозданием диска.'
            )
        if backing.resolve() != image.resolve():
            subprocess.run(['qemu-img', 'rebase', '-u', '-F', fmt, '-b', str(image), str(overlay)],
                           check=True, timeout=15)

    @staticmethod
    def mac(slot, port):
        return f'52:54:00:00:{slot:02x}:{port:02x}'

    def data_mac(self, node, port):
        index = 128 + port if port == node.get('management', MAX_PORTS + 1) else port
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
        self.real.close()
        self.notifier.close()
        self.fabric.close()
        self.instance.close()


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
    parser.add_argument('--reset-admin', nargs='+', metavar='USER', help='Reset an admin account with a password prompt')
    args = parser.parse_args()
    os.umask(0o077)
    state = args.state.resolve()
    try:
        store = LabStore(state)
        if args.reset_admin:
            with (state / 'lock').open('a') as guard:
                try:
                    fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as exc:
                    raise RuntimeError('Остановите сервис перед восстановлением учётной записи.') from exc
                auth = AuthManager(store)
                if len(args.reset_admin) > 2:
                    parser.error('Укажите имя пользователя для --reset-admin')
                password = args.reset_admin[1] if len(args.reset_admin) == 2 else getpass('Новый пароль: ')
                pub = auth.reset_admin_cli(args.reset_admin[0], password)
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
