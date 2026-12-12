"""Portable snapshots of a stopped lab and recovery of interrupted restores."""

from datetime import datetime, timezone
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

from routeros import IMAGE_RAW_HASH


MAX_ARCHIVE = 9 * 1024**3
MAX_GRAPH = 10 * 1024**2
MAX_DISK = 576 * 1024**2
MAX_DISK_CAPACITY = 512 * 1024**2
RESTORE = '.restore-lab'


class ArchiveError(ValueError):
    pass


def configuration_name(name):
    if not isinstance(name, str) or not name.strip() or len(name) > 80 or not name.isprintable():
        raise ArchiveError('Введите название конфигурации длиной до 80 символов')
    return name.strip()


def manifest(name):
    return {'version': 1, 'name': configuration_name(name), 'created': datetime.now(timezone.utc).isoformat(),
            'image_sha256': IMAGE_RAW_HASH}


def read_json(archive, name, limit):
    if archive.getinfo(name).file_size > limit:
        raise ArchiveError('Слишком большой файл с данными архива')
    with archive.open(name) as source:
        return json.load(source)


def describe(archive):
    data = read_json(archive, 'manifest.json', 4096)
    if not isinstance(data, dict) or type(data.get('version')) is not int or data['version'] != 1:
        raise ArchiveError('Архив не совместим с этой версией стенда')
    image_hash = data.get('image_sha256')
    if image_hash is not None and not isinstance(image_hash, str):
        raise ArchiveError('Архив не совместим с этой версией стенда')
    name = configuration_name(data.get('name'))
    created = data.get('created')
    if not isinstance(created, str) or datetime.fromisoformat(created).tzinfo is None:
        raise ArchiveError('В архиве отсутствует корректная дата сохранения')
    return {'name': name, 'created': created}


def create_archive(destination, graph, runtime, name):
    details = manifest(name)
    topology = json.dumps(graph, ensure_ascii=False).encode('utf-8')
    if len(topology) > MAX_GRAPH:
        raise ArchiveError('Слишком большой файл с данными архива')
    manifest_data = json.dumps(details, ensure_ascii=False).encode('utf-8')
    total = len(topology) + len(manifest_data)
    with tempfile.TemporaryDirectory(dir=runtime.parent, prefix='.archive-') as scratch:
        disk_copy = Path(scratch) / 'disk.qcow2'
        with ZipFile(destination, 'w', compression=ZIP_DEFLATED, compresslevel=3) as archive:
            archive.writestr('manifest.json', manifest_data)
            archive.writestr('topology.json', topology)
            for node in graph['nodes']:
                if node.get('kind', 'router') != 'router':
                    continue
                slot = node['id']
                overlay = runtime / f'{slot}.qcow2'
                ready = runtime / f'{slot}.ready'
                if not overlay.exists() and not ready.exists():
                    continue
                if not overlay.is_file() or not ready.is_file():
                    raise ArchiveError(f'{node["name"]}: не найден диск или маркер готовности CHR')
                subprocess.run(['qemu-img', 'convert', '-f', 'qcow2', '-O', 'qcow2', str(overlay), str(disk_copy)],
                               check=True, timeout=90, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                if disk_copy.stat().st_size > MAX_DISK:
                    raise ArchiveError(f'{node["name"]}: размер диска CHR превышает допустимый')
                validate_disk_header(disk_copy)
                hardware = runtime / f'{slot}.hardware.json'
                files = [(disk_copy, 'qcow2'), (ready, 'ready')]
                if hardware.is_file():
                    files.append((hardware, 'hardware.json'))
                for path, extension in files:
                    total += path.stat().st_size
                    if total > MAX_ARCHIVE:
                        raise ArchiveError('Размер данных стенда превышает допустимый для архива')
                    archive.write(path, f'run/{slot}.{extension}')
                disk_copy.unlink()
    if destination.tell() > MAX_ARCHIVE:
        raise ArchiveError('Размер архива превышает допустимый')
    return details


def validate_disk_header(path):
    with path.open('rb') as source:
        header = source.read(104)
    if len(header) != 104:
        raise ArchiveError('Некорректный диск CHR в архиве')
    magic, version, backing, length, bits, capacity, encryption = struct.unpack_from('>4sIQIIQI', header)
    incompatible, = struct.unpack_from('>Q', header, 72)
    if (magic != b'QFI\xfb' or version != 3 or backing or length or not 9 <= bits <= 21
            or not 0 < capacity <= MAX_DISK_CAPACITY or encryption or incompatible):
        raise ArchiveError('В архиве нужен автономный диск CHR без внешних зависимостей')


def validate_disk(path):
    validate_disk_header(path)
    subprocess.run(['qemu-img', 'check', '-q', '-f', 'qcow2', str(path)], check=True, timeout=60,
                   stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def stage_archive(file, workspace, validate_graph):
    runtime = workspace / 'run'
    runtime.mkdir(mode=0o700)
    try:
        with ZipFile(file) as archive:
            entries = archive.infolist()
            names = set(archive.namelist())
            if (len(entries) != len(names) or len(entries) > 260 or sum(e.file_size for e in entries) > MAX_ARCHIVE
                    or any(e.flag_bits & 1 or e.is_dir() for e in entries)):
                raise ArchiveError('Архив содержит недопустимые или слишком большие записи')
            describe(archive)
            graph = validate_graph(read_json(archive, 'topology.json', MAX_GRAPH))
            router_ids = {node['id'] for node in graph['nodes'] if node.get('kind', 'router') == 'router'}
            disks, ready, hardware = set(), set(), set()
            allowed = {'manifest.json', 'topology.json'}
            for slot in router_ids:
                allowed.update(f'run/{slot}.{ext}' for ext in ('qcow2', 'ready', 'hardware.json'))
            if not names <= allowed:
                raise ArchiveError('Архив содержит неизвестные файлы или устройства')
            for entry in entries:
                if not entry.filename.startswith('run/'):
                    continue
                filename = Path(entry.filename).name
                slot, extension = filename.split('.', 1)
                target = runtime / filename
                if extension == 'qcow2':
                    if not 0 < entry.file_size <= MAX_DISK:
                        raise ArchiveError('Размер диска CHR превышает допустимый')
                    with archive.open(entry) as source, target.open('wb') as destination:
                        shutil.copyfileobj(source, destination)
                    validate_disk(target)
                    disks.add(slot)
                elif extension == 'ready':
                    if entry.file_size > 32:
                        raise ArchiveError('Некорректный маркер готовности CHR')
                    token = archive.read(entry)
                    if not re.fullmatch(rb'[0-9a-f]{24}\n?', token):
                        raise ArchiveError('Некорректный маркер готовности CHR')
                    target.write_bytes(token)
                    ready.add(slot)
                else:
                    data = read_json(archive, entry.filename, 4096)
                    if (not isinstance(data, dict) or not {'ports', 'management'} <= set(data)
                            or not set(data) <= {'ports', 'portNames', 'management', 'services', 'image', 'nicDriver'}
                            or data.get('nicDriver', 'virtio-net-pci') not in ('virtio-net-pci', 'e1000')
                            or not isinstance(data['ports'], list) or not 1 <= len(data['ports']) <= 54
                            or any(type(port) is not int or not 1 <= port <= 54 for port in data['ports'])
                            or len(set(data['ports'])) != len(data['ports'])
                            or type(data['management']) is not int or not 2 <= data['management'] <= 55):
                        raise ArchiveError('Некорректные данные портов CHR')
                    target.write_text(json.dumps(data), encoding='utf-8')
                    hardware.add(slot)
            if disks != ready or not hardware <= disks:
                raise ArchiveError('В архиве не хватает файлов состояния CHR')
    except ArchiveError:
        raise
    except (BadZipFile, KeyError, ValueError, UnicodeError, RuntimeError, subprocess.SubprocessError) as exc:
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
