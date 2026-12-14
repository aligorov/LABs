"""Portable snapshots of a stopped lab and recovery of interrupted restores."""

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import struct
import subprocess
import tempfile
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from lab_store import sha256_file
from routeros import IMAGE_RAW_HASH
from template_store import MAX_TEMPLATE, check_templates, merge_template, required_templates


MAX_ARCHIVE = 9 * 1024**3
MAX_GRAPH = 10 * 1024**2
MAX_MANIFEST = 128 * 1024
MAX_VM_CAPACITY = 2 * 1024**4
MAX_DISK = 576 * 1024**2
MAX_DISK_CAPACITY = 512 * 1024**2
RESTORE = '.restore-lab'


class ArchiveError(ValueError):
    pass


class LegacyArchive(ArchiveError):
    pass


def configuration_name(name):
    if not isinstance(name, str) or not name.strip() or len(name) > 80 or not name.isprintable():
        raise ArchiveError('Введите название конфигурации длиной до 80 символов')
    return name.strip()


def manifest(name):
    return {'version': 2, 'name': configuration_name(name), 'created': datetime.now(timezone.utc).isoformat(),
            'image_sha256': IMAGE_RAW_HASH}


def read_json(archive, name, limit):
    if archive.getinfo(name).file_size > limit:
        raise ArchiveError('Слишком большой файл с данными архива')
    with archive.open(name) as source:
        return json.load(source)


def describe(archive):
    data = read_json(archive, 'manifest.json', MAX_MANIFEST)
    if not isinstance(data, dict) or type(data.get('version')) is not int or data['version'] not in (1, 2):
        raise ArchiveError('Архив не совместим с этой версией стенда')
    image_hash = data.get('image_sha256')
    if image_hash is not None and not isinstance(image_hash, str):
        raise ArchiveError('Архив не совместим с этой версией стенда')
    name = configuration_name(data.get('name'))
    created = data.get('created')
    if not isinstance(created, str) or datetime.fromisoformat(created).tzinfo is None:
        raise ArchiveError('В архиве отсутствует корректная дата сохранения')
    return {'name': name, 'created': created, 'version': data['version'],
            'diskCount': sum(bool(re.fullmatch(r'run/\d+\.qcow2', path)) for path in archive.namelist())}


def disk_info(path):
    return json.loads(subprocess.check_output(
        ['qemu-img', 'info', '-f', 'qcow2', '--output=json', str(path)], timeout=30))


def portable_disks(overlay, scratch, kind):
    """Keep all internal snapshots. Rewrite only a private copy of the backing reference."""
    info = disk_info(overlay)
    backing = info.get('backing-filename')
    if not backing:
        validate_disk(overlay, kind)
        return [overlay]
    base = overlay.parent / backing
    if not base.is_file():
        raise ArchiveError(f'У диска {overlay.name} отсутствует базовый образ')
    copy = scratch / overlay.name
    if info.get('snapshots'):
        # Internal snapshots share the overlay's base. Preserve them and include one
        # autonomous, byte-equivalent base next to the overlay, using a relative path.
        portable_base = scratch / f'{overlay.stem}.base.qcow2'
        subprocess.run(['qemu-img', 'convert', '-f', info.get('backing-filename-format') or 'raw',
                        '-O', 'qcow2', str(base), str(portable_base)], check=True, timeout=600,
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        validate_disk(portable_base, kind)
        shutil.copyfile(overlay, copy)
        subprocess.run(['qemu-img', 'rebase', '-u', '-f', 'qcow2', '-F', 'qcow2', '-b',
                        portable_base.name, str(copy)], check=True, timeout=90,
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        validate_disk(copy, kind, portable_base.name)
        return [portable_base, copy]
    subprocess.run(['qemu-img', 'convert', '-f', 'qcow2', '-O', 'qcow2', str(overlay), str(copy)],
                   check=True, timeout=600, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    validate_disk(copy, kind)
    return [copy]


def create_archive(destination, graph, runtime, name, templates=None):
    details = manifest(name)
    topology = json.dumps(graph, ensure_ascii=False).encode('utf-8')
    if len(topology) > MAX_GRAPH:
        raise ArchiveError('Слишком большой файл с данными архива')
    files = {'topology.json': {'size': len(topology), 'sha256': hashlib.sha256(topology).hexdigest()}}
    total = len(topology)
    with ZipFile(destination, 'w', compression=ZIP_DEFLATED, compresslevel=3) as archive:
        archive.writestr('topology.json', topology)
        catalog = templates or {}
        try:
            check_templates(catalog, graph)
        except ValueError as exc:
            raise ArchiveError(str(exc)) from exc
        for config in sorted(required_templates(graph)):
            key = f'configs/{config}'
            raw = catalog[config].encode('utf-8')
            total += len(raw)
            files[key] = {'size': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()}
            archive.writestr(key, raw)
        for node in graph['nodes']:
            kind = node.get('kind', 'router')
            if kind not in ('router', 'qemu'):
                continue
            slot = node['id']
            overlay = runtime / f'{slot}.qcow2'
            ready = runtime / f'{slot}.ready'
            if not overlay.exists() and not ready.exists():
                continue
            if not overlay.is_file() or (kind == 'router' and not ready.is_file()):
                raise ArchiveError(f'{node["name"]}: нет диска или маркера готовности CHR')
            with tempfile.TemporaryDirectory(dir=runtime.parent, prefix='.archive-') as scratch:
                paths = portable_disks(overlay, Path(scratch), kind)
                if kind == 'router':
                    if ready.stat().st_size > 32 or not re.fullmatch(rb'[0-9a-f]{24}\n?', ready.read_bytes()):
                        raise ArchiveError('Некорректный маркер готовности CHR')
                    paths.append(ready)
                    hardware = runtime / f'{slot}.hardware.json'
                    if hardware.is_file():
                        if hardware.stat().st_size > 4096:
                            raise ArchiveError('Слишком большой аппаратный профиль CHR')
                        validate_hardware(json.loads(hardware.read_bytes()))
                        paths.append(hardware)
                for path in paths:
                    size = path.stat().st_size
                    total += size
                    if total > MAX_ARCHIVE:
                        raise ArchiveError('Размер данных стенда превышает допустимый для архива')
                    key = f'run/{path.name}'
                    files[key] = {'size': size, 'sha256': sha256_file(path)}
                    archive.write(path, key)
        metadata = json.dumps({**details, 'files': files}, ensure_ascii=False).encode('utf-8')
        if len(metadata) > MAX_MANIFEST or total + len(metadata) > MAX_ARCHIVE:
            raise ArchiveError('Размер данных стенда превышает допустимый для архива')
        archive.writestr('manifest.json', metadata)
    if destination.tell() > MAX_ARCHIVE:
        raise ArchiveError('Размер архива превышает допустимый')
    return details


def validate_disk_header(path, kind='router', expected_base=None):
    max_capacity = MAX_DISK_CAPACITY if kind == 'router' else MAX_VM_CAPACITY
    if not 0 < path.stat().st_size <= (MAX_DISK if kind == 'router' else MAX_ARCHIVE):
        raise ArchiveError('Недопустимый размер образа')
    with path.open('rb') as source:
        header = source.read(104)
        if len(header) != 104:
            raise ArchiveError('Некорректный диск в архиве')
        magic, version, backing, length, bits, capacity, encryption = struct.unpack_from('>4sIQIIQI', header)
        incompatible, = struct.unpack_from('>Q', header, 72)
        if (magic != b'QFI\xfb' or version != 3 or not 9 <= bits <= 21
                or not 0 < capacity <= max_capacity or encryption or incompatible):
            raise ArchiveError('Неподдерживаемый формат или размер диска QCOW2')
        if expected_base:
            if not 104 <= backing <= (1 << bits) - length or length != len(expected_base):
                raise ArchiveError('Некорректная ссылка на базовый образ')
            source.seek(backing)
            if source.read(length) != expected_base.encode('ascii'):
                raise ArchiveError('Диск ссылается на посторонний базовый образ')
        elif backing or length:
            raise ArchiveError('Отсутствует автономный базовый образ')


def validate_disk(path, kind='router', expected_base=None):
    validate_disk_header(path, kind, expected_base)
    if expected_base and disk_info(path).get('backing-filename-format') != 'qcow2':
        raise ArchiveError('Некорректный формат базового образа')
    subprocess.run(['qemu-img', 'check', '-q', '-f', 'qcow2', str(path)], check=True, timeout=180,
                   stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def validate_hardware(data):
    if (not isinstance(data, dict) or not {'ports', 'management'} <= set(data)
            or not set(data) <= {'ports', 'portNames', 'management', 'services', 'image', 'nicDriver'}
            or data.get('nicDriver', 'virtio-net-pci') not in ('virtio-net-pci', 'e1000')
            or not isinstance(data['ports'], list) or not 1 <= len(data['ports']) <= 54
            or any(type(port) is not int or not 1 <= port <= 54 for port in data['ports'])
            or len(set(data['ports'])) != len(data['ports'])
            or type(data['management']) is not int or not 2 <= data['management'] <= 55):
        raise ArchiveError('Некорректные данные портов CHR')


def verify_file(files, entry, digest):
    if files is not None and files.get(entry.filename) != {'size': entry.file_size, 'sha256': digest}:
        raise ArchiveError(f'Содержимое {entry.filename} не совпадает с манифестом')


def stage_archive(file, workspace, validate_graph, *, allow_legacy=False, templates=None):
    runtime = workspace / 'run'
    runtime.mkdir(mode=0o700)
    try:
        with ZipFile(file) as archive:
            entries = archive.infolist()
            names = set(archive.namelist())
            if (len(entries) != len(names) or len(entries) > 322 or sum(e.file_size for e in entries) > MAX_ARCHIVE
                    or any(e.flag_bits & 1 or e.is_dir() for e in entries)):
                raise ArchiveError('Архив содержит недопустимые или слишком большие записи')
            version = describe(archive)['version']
            files = None
            if version == 1 and not allow_legacy:
                raise LegacyArchive('Старый архив v1 не содержит дисков QEMU и именованных снимков. '
                                    'Загрузка заменит общий стенд. Продолжить с отдельной резервной копией?')
            if version == 2:
                files = read_json(archive, 'manifest.json', MAX_MANIFEST).get('files')
                if not isinstance(files, dict) or set(files) != names - {'manifest.json'}:
                    raise ArchiveError('Состав архива не совпадает с манифестом')
            topo = archive.getinfo('topology.json')
            if topo.file_size > MAX_GRAPH:
                raise ArchiveError('Слишком большой файл схемы')
            topology = archive.read(topo)
            verify_file(files, topo, hashlib.sha256(topology).hexdigest())
            graph = validate_graph(json.loads(topology))
            allowed = {'manifest.json', 'topology.json'}
            catalog = templates if templates is not None else {}
            for config in required_templates(graph):
                key = f'configs/{config}'
                if version == 2 and key in names:
                    entry = archive.getinfo(key)
                    if entry.file_size > MAX_TEMPLATE:
                        raise ArchiveError(f'Слишком большой шаблон {config}')
                    raw = archive.read(entry)
                    verify_file(files, entry, hashlib.sha256(raw).hexdigest())
                    try:
                        merge_template(catalog, config, raw)
                    except ValueError as exc:
                        raise ArchiveError(str(exc)) from exc
                    allowed.add(key)
                elif config not in catalog:
                    raise ArchiveError(f'Для восстановления необходим шаблон RouterOS {config}')
            disks = []
            for node in graph['nodes']:
                kind = node.get('kind', 'router')
                if kind != 'router' and not (kind == 'qemu' and version == 2):
                    continue
                slot = node['id']
                disk = runtime / f'{slot}.qcow2'
                base = runtime / f'{slot}.base.qcow2'
                if f'run/{disk.name}' not in names:
                    continue
                expected_base = None
                allowed.add(f'run/{disk.name}')
                if version == 2 and f'run/{base.name}' in names:
                    allowed.add(f'run/{base.name}')
                    disks.append((base, kind, None))
                    expected_base = base.name
                disks.append((disk, kind, expected_base))
                if kind == 'router':
                    if f'run/{slot}.ready' not in names:
                        raise ArchiveError('В архиве не хватает файлов состояния CHR')
                    allowed.update((f'run/{slot}.ready', f'run/{slot}.hardware.json'))
            if not names <= allowed:
                raise ArchiveError('Архив содержит неизвестные файлы или устройства')
            for entry in entries:
                if not entry.filename.startswith('run/'):
                    continue
                target = runtime / Path(entry.filename).name
                if target.suffix == '.ready':
                    if entry.file_size > 32 or not re.fullmatch(rb'[0-9a-f]{24}\n?', archive.read(entry)):
                        raise ArchiveError('Некорректный маркер готовности CHR')
                elif target.suffix == '.json':
                    validate_hardware(read_json(archive, entry.filename, 4096))
                with archive.open(entry) as source, target.open('xb') as destination:
                    shutil.copyfileobj(source, destination, length=1024**2)
                verify_file(files, entry, sha256_file(target))
            for path, kind, expected_base in disks:
                validate_disk(path, kind, expected_base)
    except ArchiveError:
        raise
    except (BadZipFile, KeyError, TypeError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        raise ArchiveError('Не удалось прочитать или проверить архив стенда') from exc
    return graph


def sync_directory(path):
    """Persist directory entries at the boundaries of the restore transaction."""
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def recover_restore(state, committed_restore=None):
    transaction = state / RESTORE
    if not transaction.exists():
        return
    marker = transaction / 'restore-id'
    if marker.is_file():
        complete = json.loads(marker.read_text(encoding='ascii')) == committed_restore
    else:
        complete = (transaction / 'complete').is_file()
    if not complete:
        for name in ('topology.json', 'run'):
            original = transaction / ('previous-' + name)
            current = state / name
            if original.exists():
                if current.exists():
                    current.rename(transaction / ('replaced-' + name))
                original.rename(current)
        sync_directory(transaction)
    sync_directory(state)
    # Remove the recovery marker and its contents from the active namespace
    # together: interruption during recursive cleanup must not trigger rollback.
    retired = state / ('.retired-restore-' + secrets.token_hex(8))
    transaction.rename(retired)
    sync_directory(state)
    shutil.rmtree(retired)
