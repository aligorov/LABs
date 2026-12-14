"""RouterOS CHR firmware catalog, resumable downloader, and local image store."""

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import secrets
import shutil
import threading
import time
import urllib.error
import urllib.request
from zipfile import BadZipFile, ZipFile
import zlib

from archive_store import sync_directory
from lab_store import LabStore, legacy_json, sha256_file

VERSION_RE = re.compile(r'^[0-9]+\.[0-9]+(?:\.[0-9]+|(?:rc|beta|alpha)[0-9]+)?$')
IMAGE_ID_RE = re.compile(r'^[A-Za-z0-9._-]{1,80}$')
MAX_UPLOAD = 2048 * 1024 * 1024
MIN_DISK_BYTES = 8 * 1024 * 1024
QCOW2_MAGIC = b'QFI\xfb'

VENDOR_FEEDS = {
    'openwrt-24.10': {
        'id': 'openwrt-24.10',
        'vendor': 'openwrt',
        'label': 'OpenWrt 24.10.0 (x86_64)',
        'version': '24.10.0',
        'filename': 'openwrt-24.10.0-x86-64.img',
        'url': 'https://downloads.openwrt.org/releases/24.10.0/targets/x86/64/openwrt-24.10.0-x86-64-generic-ext4-combined.img.gz',
        'archive': 'gz',
        'note': '~14 МиБ сжатый · быстрый роутер/AP',
    },
    'alpine-3.21': {
        'id': 'alpine-3.21',
        'vendor': 'alpine',
        'label': 'Alpine Linux 3.21 Cloud (x86_64)',
        'version': '3.21.0',
        'filename': 'alpine-3.21.0-x86_64.qcow2',
        'url': 'https://dl-cdn.alpinelinux.org/alpine/v3.21/releases/cloud/nocloud_alpine-3.21.0-x86_64-bios-tiny-metal-r0.qcow2',
        'archive': None,
        'note': '~45 МиБ · лёгкий Linux/FRR, root без пароля',
    },
    'debian-12': {
        'id': 'debian-12',
        'vendor': 'debian',
        'label': 'Debian 12 Bookworm Cloud (amd64)',
        'version': '12-bookworm',
        'filename': 'debian-12-nocloud-amd64.qcow2',
        'url': 'https://cloud.debian.org/images/cloud/bookworm/latest/debian-12-nocloud-amd64.qcow2',
        'archive': None,
        'note': '~402 МиБ · полный Debian Linux/FRR/Nginx',
    },
}

KNOWN_HASHES = {
    '7.25.2': {
        'zip_sha256': 'b0df0acb3f2070fb94d9e30bd8a8566bb622034786bb4f759f837cf2aa05bacb',
        'raw_sha256': '18ccb9a61c92a220a1f55f6077f7da3601f02b45eadf9c255b6038ac0e6b322b',
    },
}

FEEDS = (
    ('stable', 'Stable (RouterOS 7)', 'https://upgrade.mikrotik.com/routeros/NEWESTa7.stable'),
    ('long-term', 'Long-term (RouterOS 7)', 'https://upgrade.mikrotik.com/routeros/NEWESTa7.long-term'),
    ('testing', 'Testing / Beta (RouterOS 7)', 'https://upgrade.mikrotik.com/routeros/NEWESTa7.testing'),
    ('v6-long-term', 'Long-term (RouterOS 6)', 'https://upgrade.mikrotik.com/routeros/LATEST.6'),
)

DEFAULT_VERSION = '7.25.3'


class ImageError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def file_sha256(path):
    return sha256_file(path)


def detect_disk_format(path):
    with path.open('rb') as stream:
        head = stream.read(4)
    return 'qcow2' if head == QCOW2_MAGIC else 'raw'


def verify_disk_image(path):
    size = path.stat().st_size
    if size < MIN_DISK_BYTES:
        raise ImageError('Файл образа слишком мал для виртуального диска')
    with path.open('rb') as stream:
        head = stream.read(512)
    if len(head) < 4:
        raise ImageError('Повреждённый файл образа')
    if head[:4] == QCOW2_MAGIC:
        return 'qcow2'
    if len(head) == 512 and head[510:512] == b'\x55\xaa':
        return 'raw'
    raise ImageError('Файл не является загрузочным .img (MBR) или .qcow2 образом')


def safe_image_id(stem):
    cleaned = re.sub(r'[^A-Za-z0-9._-]+', '-', stem).strip('.-')
    if not cleaned:
        cleaned = 'custom-chr'
    return cleaned[:72]


class ImageManager:
    def __init__(self, state, requested_image=None, store=None):
        self.state = state
        self.directory = state / 'images'
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.packages_dir = self.directory / 'packages'
        self.packages_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.store = store if store is not None else LabStore(state)
        self.store.seed('image_settings', lambda: self._legacy_dict(self.directory / '.settings.json'))
        self.lock = threading.RLock()
        self.downloads = {}
        self.feeds_cache = None
        self.feeds_fetched_at = 0.0
        self.feeds_error = ''
        self.requested_image = requested_image
        self._default_id_cache = None
        self._bootstrap_existing()

    @staticmethod
    def _legacy_dict(path):
        try:
            data = legacy_json(path, {})
            if isinstance(data, dict):
                return data
        except (FileNotFoundError, ValueError, OSError):
            pass
        return {}

    def _read_settings(self):
        return self.store.get('image_settings')

    def _write_settings(self, data):
        self.store.set('image_settings', data)
        self._default_id_cache = None

    def _image_path(self, image_id):
        for ext in ('.img', '.qcow2'):
            candidate = self.directory / f'{image_id}{ext}'
            if candidate.is_file():
                return candidate
        return self.directory / f'{image_id}.img'

    def _write_metadata(self, image_id, meta):
        self.store.set(f'image:{image_id}', meta)
        self._default_id_cache = None

    @staticmethod
    def _vendor(image_id, meta):
        return meta.get('vendor') or ('chr' if image_id.startswith('chr-') else 'custom')

    def _publish_image(self, tmp_img, final_img, meta):
        image_id = meta['id']
        with self.lock:
            self._recover_deletions()
            if self._image_path(image_id).exists():
                raise ImageError(f'Образ {image_id} уже существует', 409)
            tmp_img.replace(final_img)
            try:
                with self.store.transaction() as db:
                    self.store.write(db, f'image:{image_id}', meta)
                    settings = self.store.read(db, 'image_settings', {})
                    current = settings.get('default')
                    if self._vendor(image_id, meta) == 'chr' and (not current or not self._image_path(current).is_file()):
                        self.store.write(db, 'image_settings', {**settings, 'default': image_id})
            except Exception:
                final_img.replace(tmp_img)
                raise
            self._default_id_cache = None

    def _recover_deletions(self):
        # The metadata row is the commit marker. A crash before the SQLite
        # transaction commits must leave the original file available on restart.
        for pending in self.directory.glob('.*.removing'):
            original = pending.with_name(pending.name[1:-len('.removing')])
            if original.suffix not in ('.img', '.qcow2') or not IMAGE_ID_RE.fullmatch(original.stem):
                continue
            if self.store.get(f'image:{original.stem}') is None:
                pending.unlink()
            elif original.exists():
                raise ImageError(f'Конфликт восстановления образа {original.name}')
            else:
                pending.rename(original)
            sync_directory(self.directory)
            self._default_id_cache = None

    def _bootstrap_existing(self):
        with self.lock:
            self._recover_deletions()
            candidates = [
                self.state / 'chr-7.25.2.img',
                Path.home() / '.local/share/mikrotik-lab/chr-7.25.2.img',
            ]
            if self.requested_image and self.requested_image.is_file() and self.requested_image.suffix != '.zip':
                candidates.insert(0, self.requested_image)
            for candidate in candidates:
                if not candidate.is_file():
                    continue
                target = self._image_path('chr-7.25.2')
                if target.exists():
                    break
                try:
                    verify_disk_image(candidate)
                except ImageError:
                    continue
                if candidate.parent == self.state:
                    candidate.replace(target)
                else:
                    shutil.copy2(candidate, target)
                self._write_metadata('chr-7.25.2', {
                    'id': 'chr-7.25.2',
                    'filename': 'chr-7.25.2.img',
                    'version': '7.25.2',
                    'channel': 'stable',
                    'source': 'local',
                    'sha256': file_sha256(target),
                    'size': target.stat().st_size,
                    'created': datetime.now(timezone.utc).isoformat(),
                })
                break

            for img in sorted([*self.directory.glob('*.img'), *self.directory.glob('*.qcow2')]):
                image_id = img.stem
                key = f'image:{image_id}'
                if self.store.get(key) is not None:
                    continue
                meta = self._legacy_dict(self.directory / f'{image_id}.json')
                if not meta:
                    meta = {
                        'id': image_id, 'filename': img.name, 'version': image_id.removeprefix('chr-'),
                        'vendor': 'chr' if image_id.startswith('chr-') else 'custom',
                        'channel': 'custom', 'source': 'local', 'sha256': file_sha256(img),
                        'size': img.stat().st_size, 'created': datetime.now(timezone.utc).isoformat(),
                    }
                self._write_metadata(image_id, meta)
            # Clean incomplete temp files from previous crash
            for stale in self.directory.glob('*.part'):
                stale.unlink(missing_ok=True)
            for stale in self.directory.glob('*.tmp'):
                stale.unlink(missing_ok=True)

            settings = self._read_settings()
            candidates = [i['id'] for i in self.list_images() if i['vendor'] == 'chr']
            if settings.get('default') not in candidates:
                if candidates:
                    settings['default'] = candidates[0]
                else:
                    settings.pop('default', None)
                self._write_settings(settings)

    def list_images(self):
        with self.lock:
            result = []
            for img in sorted([*self.directory.glob('*.img'), *self.directory.glob('*.qcow2')]):
                image_id = img.stem
                if not IMAGE_ID_RE.fullmatch(image_id):
                    continue
                meta = self.store.get(f'image:{image_id}', {})
                stat = img.stat()
                vendor = self._vendor(image_id, meta)
                result.append({
                    'id': image_id,
                    'filename': img.name,
                    'vendor': vendor,
                    'format': 'qcow2' if img.suffix == '.qcow2' else 'raw',
                    'version': meta.get('version', image_id),
                    'channel': meta.get('channel', 'custom'),
                    'source': meta.get('source', 'local'),
                    'sha256': meta.get('sha256', ''),
                    'size': stat.st_size,
                    'created': meta.get('created', datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat()),
                })
            result.sort(key=lambda item: item['created'], reverse=True)
            return result

    def default_image_id(self):
        with self.lock:
            now = time.monotonic()
            cached = self._default_id_cache
            if cached and now - cached[0] < 4.0:
                return cached[1]
            default_id = self._read_settings().get('default')
            try:
                self.get_image_path(default_id, kind='router')
            except ImageError:
                default_id = next((i['id'] for i in self.list_images() if i['vendor'] == 'chr'), None)
            self._default_id_cache = (now, default_id)
            return default_id

    def set_default(self, image_id):
        with self.lock:
            self.get_image_path(image_id, kind='router')
            self._write_settings({**self._read_settings(), 'default': image_id})
            return image_id

    def get_image_path(self, image_id, *, kind=None):
        if not isinstance(image_id, str) or not IMAGE_ID_RE.fullmatch(image_id):
            raise ImageError('Некорректный идентификатор образа')
        with self.lock:
            path = self._image_path(image_id)
            if not path.is_file():
                raise ImageError(f'Образ прошивки {image_id} не найден. Скачайте его в разделе «Прошивки».', 404)
            if kind is not None:
                vendor = self._vendor(image_id, self.store.get(f'image:{image_id}', {}))
                if kind != ('router' if vendor == 'chr' else 'qemu'):
                    raise ImageError(f'Образ {image_id} несовместим с этим типом устройства')
            return path

    def delete_image(self, image_id, used_images=()):
        with self.lock:
            self._recover_deletions()
            path = self.get_image_path(image_id)
            if image_id in used_images:
                raise ImageError('Образ используется одним из устройств в топологии', 409)
            settings = self._read_settings()
            if settings.get('default') == image_id:
                remaining = [i['id'] for i in self.list_images() if i['id'] != image_id and i['vendor'] == 'chr']
                if remaining:
                    settings['default'] = remaining[0]
                else:
                    settings.pop('default', None)
            if self.store.get(f'image:{image_id}') is None:
                self._write_metadata(image_id, {'id': image_id, 'filename': path.name})
            pending = path.with_name(f'.{path.name}.removing')
            path.replace(pending)
            try:
                sync_directory(self.directory)
                with self.store.transaction() as db:
                    db.execute('DELETE FROM lab_state WHERE key = ?', (f'image:{image_id}',))
                    self.store.write(db, 'image_settings', settings)
            except Exception:
                pending.replace(path)
                sync_directory(self.directory)
                raise
            self._default_id_cache = None
            try:
                pending.unlink(missing_ok=True)
                sync_directory(self.directory)
            except OSError:
                # The deletion is committed. Retry cleanup at startup or before the next write.
                pass

    def fetch_feeds(self, force=False):
        with self.lock:
            now = time.monotonic()
            if not force and self.feeds_cache is not None and now - self.feeds_fetched_at < 300:
                return self.feeds_cache, self.feeds_error

        feeds = []
        errors = []
        for channel, label, url in FEEDS:
            try:
                req = urllib.request.Request(url, headers={'User-Agent': 'MikroTik-Lab/1.0'})
                with urllib.request.urlopen(req, timeout=6) as resp:
                    text = resp.read(256).decode('utf-8', 'replace').strip()
                parts = text.split()
                if parts and VERSION_RE.fullmatch(parts[0]):
                    version = parts[0]
                    feeds.append({
                        'channel': channel,
                        'label': label,
                        'version': version,
                        'imageId': f'chr-{version}',
                        'url': f'https://download.mikrotik.com/routeros/{version}/chr-{version}.img.zip',
                    })
            except (OSError, ValueError, urllib.error.URLError) as exc:
                errors.append(f'{channel}: {exc}')

        if not any(item['version'] == '7.25.2' for item in feeds):
            feeds.append({
                'channel': 'pinned',
                'label': 'Проверенная сборка (SHA-256)',
                'version': '7.25.2',
                'imageId': 'chr-7.25.2',
                'url': 'https://download.mikrotik.com/routeros/7.25.2/chr-7.25.2.img.zip',
            })

        with self.lock:
            if feeds:
                self.feeds_cache = feeds
                self.feeds_fetched_at = time.monotonic()
                self.feeds_error = '; '.join(errors) if len(errors) == len(FEEDS) else ''
            elif self.feeds_cache is None:
                self.feeds_cache = feeds
                self.feeds_error = '; '.join(errors)
            return self.feeds_cache, self.feeds_error

    def start_download(self, version, channel=''):
        if not isinstance(version, str) or not VERSION_RE.fullmatch(version.strip()):
            raise ImageError('Укажите корректную версию RouterOS, например 7.25.3, 7.26rc2 или 7.24.8')
        version = version.strip()
        image_id = f'chr-{version}'
        url = f'https://download.mikrotik.com/routeros/{version}/chr-{version}.img.zip'
        with self.lock:
            if self._image_path(image_id).is_file():
                raise ImageError(f'Образ {image_id} уже загружен', 409)
            existing = self.downloads.get(image_id)
            if existing and existing['status'] in ('downloading', 'extracting'):
                return self._download_public(existing)
            state = {
                'id': image_id,
                'version': version,
                'channel': channel or 'custom',
                'url': url,
                'status': 'downloading',
                'phase': 'Подключение к download.mikrotik.com…',
                'downloaded': 0,
                'total': 0,
                'speed': 0,
                'error': '',
                'cancel': threading.Event(),
                'done': threading.Event(),
            }
            self.downloads[image_id] = state
            threading.Thread(target=self._download_worker, args=(state,), daemon=True).start()
            return self._download_public(state)

    def cancel_download(self, image_id):
        with self.lock:
            state = self.downloads.get(image_id)
            if not state:
                raise ImageError('Загрузка не найдена', 404)
            state['cancel'].set()
            if state['status'] in ('error', 'cancelled'):
                del self.downloads[image_id]

    def _download_worker(self, state):
        image_id = state['id']
        version = state['version']
        url = state['url']
        part = self.directory / f'.{image_id}.zip.part'
        tmp_img = self.directory / f'.{image_id}.img.tmp'
        final_img = self._image_path(image_id)
        try:
            max_attempts = 8
            for attempt in range(1, max_attempts + 1):
                if state['cancel'].is_set():
                    raise ImageError('Загрузка отменена')
                offset = part.stat().st_size if part.is_file() else 0
                headers = {'User-Agent': 'MikroTik-Lab/1.0'}
                if offset > 0:
                    headers['Range'] = f'bytes={offset}-'
                req = urllib.request.Request(url, headers=headers)
                try:
                    with urllib.request.urlopen(req, timeout=35) as resp:
                        code = getattr(resp, 'status', 200)
                        if offset > 0 and code == 200:
                            # Server ignored Range header; restart from 0
                            offset = 0
                            mode = 'wb'
                        elif offset > 0 and code == 206:
                            mode = 'ab'
                        else:
                            mode = 'wb'
                        content_len = resp.headers.get('Content-Length')
                        total = (offset + int(content_len)) if content_len and content_len.isdigit() else 0
                        with self.lock:
                            state['downloaded'] = offset
                            if total:
                                state['total'] = total
                            state['phase'] = 'Скачивание архива CHR…'

                        window_bytes = 0
                        window_start = time.monotonic()
                        with part.open(mode) as out:
                            while not state['cancel'].is_set():
                                chunk = resp.read(65536)
                                if not chunk:
                                    break
                                out.write(chunk)
                                offset += len(chunk)
                                window_bytes += len(chunk)
                                now = time.monotonic()
                                elapsed = now - window_start
                                if elapsed >= 0.5:
                                    speed = int(window_bytes / elapsed)
                                    window_bytes = 0
                                    window_start = now
                                    with self.lock:
                                        state['downloaded'] = offset
                                        state['speed'] = speed
                        if state['cancel'].is_set():
                            raise ImageError('Загрузка отменена')
                        with self.lock:
                            state['downloaded'] = offset
                            if total == 0 or offset >= total:
                                break
                            # Partial read ended early; loop to resume
                except urllib.error.HTTPError as exc:
                    if exc.code == 416 and part.is_file() and part.stat().st_size > 0:
                        break
                    if exc.code == 404:
                        raise ImageError(f'Версия RouterOS CHR {version} не найдена на сервере MikroTik (HTTP 404)')
                    if attempt == max_attempts:
                        raise ImageError(f'Ошибка HTTP {exc.code} при скачивании CHR {version}') from exc
                    time.sleep(min(attempt, 4))
                except (OSError, TimeoutError, urllib.error.URLError) as exc:
                    if attempt == max_attempts:
                        raise ImageError(f'Не удалось скачать CHR {version}: {exc}') from exc
                    with self.lock:
                        state['phase'] = f'Повторная докачка (попытка {attempt + 1}/{max_attempts})…'
                    time.sleep(min(attempt, 4))

            if state['cancel'].is_set():
                raise ImageError('Загрузка отменена')

            with self.lock:
                state['status'] = 'extracting'
                state['speed'] = 0
                state['phase'] = 'Проверка и распаковка образа…'

            known = KNOWN_HASHES.get(version)
            if known and file_sha256(part) != known['zip_sha256']:
                raise ImageError(f'Ошибка SHA-256 архива CHR {version}')

            self._extract_zip(part, tmp_img, expected_member=f'chr-{version}.img')
            raw_hash = file_sha256(tmp_img)
            if known and raw_hash != known['raw_sha256']:
                raise ImageError(f'Ошибка SHA-256 распакованного диска CHR {version}')
            verify_disk_image(tmp_img)

            self._publish_image(tmp_img, final_img, {
                'id': image_id,
                'filename': final_img.name,
                'version': version,
                'channel': state['channel'],
                'source': 'official',
                'url': url,
                'sha256': raw_hash,
                'size': tmp_img.stat().st_size,
                'created': datetime.now(timezone.utc).isoformat(),
            })
            with self.lock:
                state['status'] = 'done'
                state['phase'] = 'Готово'
                self.downloads.pop(image_id, None)
        except Exception as exc:
            with self.lock:
                state['status'] = 'cancelled' if state['cancel'].is_set() else 'error'
                state['speed'] = 0
                state['error'] = str(exc)
                state['phase'] = 'Отменено' if state['cancel'].is_set() else 'Ошибка'
                if state['cancel'].is_set():
                    self.downloads.pop(image_id, None)
        finally:
            part.unlink(missing_ok=True)
            tmp_img.unlink(missing_ok=True)
            state['done'].set()

    @staticmethod
    def _extract_zip(zip_path, dst_img, expected_member=None):
        try:
            with ZipFile(zip_path) as archive:
                img_members = [info for info in archive.infolist()
                               if not info.is_dir() and info.filename.lower().endswith('.img')]
                if not img_members:
                    raise ImageError('В ZIP-архиве отсутствует .img-файл диска')
                chosen = None
                if expected_member:
                    chosen = next((m for m in img_members if Path(m.filename).name == expected_member), None)
                if chosen is None:
                    chosen = img_members[0]
                if chosen.file_size > MAX_UPLOAD:
                    raise ImageError('Размер распакованного образа превышает 512 МиБ')
                with archive.open(chosen) as src, dst_img.open('wb') as out:
                    shutil.copyfileobj(src, out)
        except BadZipFile as exc:
            raise ImageError('Загруженный файл не является корректным ZIP-архивом') from exc

    @staticmethod
    def _extract_gzip(gz_path, dst_img):
        """Stream-decompress a .gz disk image, ignoring trailing metadata (e.g. OpenWrt fwtool)."""
        dec = zlib.decompressobj(16 + zlib.MAX_WBITS)
        total_out = 0
        try:
            with gz_path.open('rb') as src, dst_img.open('wb') as out:
                while True:
                    chunk = src.read(256 * 1024)
                    if not chunk:
                        break
                    data = dec.decompress(chunk)
                    if data:
                        total_out += len(data)
                        if total_out > MAX_UPLOAD:
                            raise ImageError('Размер распакованного образа превышает 2 ГиБ')
                        out.write(data)
                    if dec.eof:
                        tail = dec.unused_data
                        if tail.startswith(b'\x1f\x8b'):
                            dec = zlib.decompressobj(16 + zlib.MAX_WBITS)
                            more = dec.decompress(tail)
                            if more:
                                total_out += len(more)
                                out.write(more)
                        else:
                            break
                flush = dec.flush()
                if flush:
                    total_out += len(flush)
                    out.write(flush)
        except zlib.error as exc:
            raise ImageError(f'Повреждённый .gz архив образа: {exc}') from exc

    def upload_image(self, stream, size, filename):
        if not 0 < size <= MAX_UPLOAD:
            raise ImageError('Размер файла должен быть от 1 байта до 2 ГиБ', 413)
        raw_name = Path(filename or 'custom-image.qcow2').name
        lower = raw_name.lower()
        if not any(lower.endswith(ext) for ext in ('.img', '.qcow2', '.img.zip', '.qcow2.zip', '.img.gz', '.qcow2.gz', '.zip')):
            raise ImageError('Поддерживаются .img, .qcow2, .img.gz, .qcow2.gz и .zip')

        stem = raw_name
        for sfx in ('.qcow2.zip', '.img.zip', '.qcow2.gz', '.img.gz', '.qcow2', '.img', '.zip'):
            if lower.endswith(sfx):
                stem = raw_name[:-len(sfx)]
                break
        image_id = safe_image_id(stem)
        version_match = re.match(r'^chr-(.+)$', image_id)
        version = version_match.group(1) if version_match else image_id

        with self.lock:
            if any((self.directory / f'{image_id}{e}').is_file() for e in ('.img', '.qcow2')):
                raise ImageError(f'Образ {image_id} уже существует', 409)

        upload_id = secrets.token_hex(12)
        tmp_upload = self.directory / f'.upload-{upload_id}.part'
        tmp_img = self.directory / f'.upload-{upload_id}.img.tmp'
        try:
            remaining = size
            with tmp_upload.open('wb') as out:
                while remaining:
                    block = stream.read(min(remaining, 1024 * 1024))
                    if not block:
                        raise ImageError('Передача файла прервана')
                    out.write(block)
                    remaining -= len(block)

            if lower.endswith('.zip'):
                self._extract_zip(tmp_upload, tmp_img)
            elif lower.endswith('.gz'):
                self._extract_gzip(tmp_upload, tmp_img)
            else:
                tmp_upload.replace(tmp_img)

            fmt = verify_disk_image(tmp_img)
            ext = '.qcow2' if fmt == 'qcow2' else '.img'
            final_img = self.directory / f'{image_id}{ext}'
            raw_hash = file_sha256(tmp_img)
            vendor = 'chr' if image_id.startswith('chr-') else (
                'vyos' if 'vyos' in image_id.lower() else (
                    'openwrt' if 'openwrt' in image_id.lower() else (
                        'alpine' if 'alpine' in image_id.lower() else (
                            'debian' if 'debian' in image_id.lower() else 'custom'
                        )
                    )
                )
            )
            with self.lock:
                meta = {
                    'id': image_id,
                    'filename': final_img.name,
                    'vendor': vendor,
                    'version': version,
                    'channel': 'uploaded',
                    'source': 'upload',
                    'sha256': raw_hash,
                    'size': tmp_img.stat().st_size,
                    'created': datetime.now(timezone.utc).isoformat(),
                }
                self._publish_image(tmp_img, final_img, meta)
                return meta
        finally:
            tmp_upload.unlink(missing_ok=True)
            tmp_img.unlink(missing_ok=True)

    def start_vendor_download(self, vendor_id):
        feed = VENDOR_FEEDS.get(vendor_id)
        if not feed:
            raise ImageError(f'Неизвестный образ: {vendor_id}', 404)
        image_id = feed['id']
        with self.lock:
            if any((self.directory / f'{image_id}{e}').is_file() for e in ('.img', '.qcow2')):
                raise ImageError(f'Образ {feed["label"]} уже скачан', 409)
            existing = self.downloads.get(image_id)
            if existing and existing['status'] == 'downloading':
                return self._download_public(existing)
            state = {
                'id': image_id,
                'version': feed['version'],
                'channel': feed['vendor'],
                'status': 'downloading',
                'phase': f'Подключение к {feed["label"]}…',
                'total': 0,
                'downloaded': 0,
                'speed': 0,
                'error': '',
                'cancel': threading.Event(),
                'done': threading.Event(),
            }
            self.downloads[image_id] = state
            threading.Thread(target=self._run_vendor_download, args=(state, feed), daemon=True).start()
            return self._download_public(state)

    def _run_vendor_download(self, state, feed):
        image_id = feed['id']
        part = self.directory / f'.{image_id}.part'
        tmp_img = self.directory / f'.{image_id}.img.tmp'
        try:
            req = urllib.request.Request(feed['url'], headers={'User-Agent': 'MikroTik-Lab/1.0'})
            with urllib.request.urlopen(req, timeout=45) as resp, part.open('wb') as out:
                total = int(resp.headers.get('Content-Length') or 0)
                with self.lock:
                    state['total'] = total
                    state['phase'] = f'Скачивание {feed["label"]}…'
                t0 = time.monotonic()
                while not state['cancel'].is_set():
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    with self.lock:
                        state['downloaded'] += len(chunk)
                        elapsed = max(0.2, time.monotonic() - t0)
                        state['speed'] = int(state['downloaded'] / elapsed)
            if state['cancel'].is_set():
                raise ImageError('Загрузка отменена')
            with self.lock:
                state['phase'] = 'Распаковка и проверка образа…'
            if feed.get('archive') == 'gz':
                self._extract_gzip(part, tmp_img)
            else:
                part.replace(tmp_img)
            fmt = verify_disk_image(tmp_img)
            ext = '.qcow2' if fmt == 'qcow2' else '.img'
            final_img = self.directory / f'{image_id}{ext}'
            raw_hash = file_sha256(tmp_img)
            self._publish_image(tmp_img, final_img, {
                'id': image_id,
                'filename': final_img.name,
                'vendor': feed['vendor'],
                'version': feed['version'],
                'channel': feed['vendor'],
                'source': 'official',
                'url': feed['url'],
                'sha256': raw_hash,
                'size': tmp_img.stat().st_size,
                'created': datetime.now(timezone.utc).isoformat(),
            })
            with self.lock:
                state['status'] = 'done'
                state['phase'] = 'Готово'
                self.downloads.pop(image_id, None)
        except Exception as exc:
            with self.lock:
                state['status'] = 'cancelled' if state['cancel'].is_set() else 'error'
                state['speed'] = 0
                state['error'] = str(exc)
                state['phase'] = 'Отменено' if state['cancel'].is_set() else 'Ошибка'
                if state['cancel'].is_set():
                    self.downloads.pop(image_id, None)
        finally:
            part.unlink(missing_ok=True)
            tmp_img.unlink(missing_ok=True)
            state['done'].set()

    @staticmethod
    def _download_public(state):
        total = state['total']
        downloaded = state['downloaded']
        percent = int(downloaded * 100 / total) if total > 0 else 0
        return {
            'id': state['id'],
            'version': state['version'],
            'channel': state['channel'],
            'status': state['status'],
            'phase': state['phase'],
            'downloaded': downloaded,
            'total': total,
            'percent': min(100, percent),
            'speed': state['speed'],
            'error': state['error'],
        }

    def list_state(self, used_images=set(), force_feeds=False):
        feeds, feed_error = self.fetch_feeds(force=force_feeds)
        with self.lock:
            default_id = self.default_image_id()
            images = []
            for item in self.list_images():
                images.append({
                    **item,
                    'isDefault': item['id'] == default_id,
                    'inUse': item['id'] in used_images,
                })
            downloads = [self._download_public(item) for item in self.downloads.values()]
        return {
            'images': images,
            'default': default_id,
            'downloads': downloads,
            'feeds': feeds,
            'vendorFeeds': list(VENDOR_FEEDS.values()),
            'feedError': feed_error,
        }

    def resolve_for_boot(self, image_id=None, progress_cb=None):
        with self.lock:
            target_id = image_id or self.default_image_id()
            if target_id:
                return self.get_image_path(target_id, kind='router'), target_id
            # No images downloaded yet: auto-download latest stable or pinned 7.25.2
            feeds, _ = self.fetch_feeds(force=False)
            version = next((f['version'] for f in feeds if f['channel'] == 'stable'), DEFAULT_VERSION)
            channel = 'stable' if any(f['version'] == version for f in feeds) else 'pinned'
            target_id = f'chr-{version}'
            if target_id not in self.downloads or self.downloads[target_id]['status'] in ('error', 'cancelled'):
                self.start_download(version, channel=channel)
            state = self.downloads[target_id]

        while not state['done'].wait(0.5):
            if progress_cb:
                pub = self._download_public(state)
                if pub['total'] > 0:
                    mb_done = pub['downloaded'] / (1024 * 1024)
                    mb_tot = pub['total'] / (1024 * 1024)
                    progress_cb(f"Скачивание CHR {version}: {pub['percent']}% ({mb_done:.1f} / {mb_tot:.1f} МиБ)")
                else:
                    progress_cb(pub['phase'])

        if state['status'] != 'done':
            raise RuntimeError(state['error'] or f'Не удалось скачать CHR {version}')
        return self.get_image_path(target_id, kind='router'), target_id

    def resolve_vendor_for_boot(self, feed_id, progress_cb=None):
        with self.lock:
            try:
                return self.get_image_path(feed_id, kind='qemu'), feed_id
            except ImageError as exc:
                if exc.status != 404:
                    raise
                self.start_vendor_download(feed_id)
                state = self.downloads.get(feed_id)
        while state and not state['done'].wait(0.5):
            if progress_cb:
                pub = self._download_public(state)
                progress_cb(pub['phase'] if pub['total'] <= 0 else f"Скачивание {feed_id}: {pub['percent']}%")
        if state and state['status'] != 'done':
            raise RuntimeError(state['error'] or f'Не удалось скачать образ {feed_id}')
        return self.get_image_path(feed_id, kind='qemu'), feed_id

    def list_extra_packages(self):
        out = {}
        if not self.packages_dir.is_dir():
            return out
        for vdir in sorted(self.packages_dir.iterdir()):
            if vdir.is_dir() and VERSION_RE.fullmatch(vdir.name):
                pkgs = []
                for npk in sorted(vdir.glob('*.npk')):
                    stem = npk.stem
                    short = stem.removesuffix(f'-{vdir.name}')
                    pkgs.append({'name': short, 'filename': npk.name, 'size': npk.stat().st_size})
                if pkgs:
                    out[vdir.name] = pkgs
        return out

    def ensure_extra_packages(self, version):
        version = (version or '').strip()
        if not VERSION_RE.fullmatch(version):
            raise ImageError('Некорректная версия RouterOS для пакетов (например 7.26rc2)')
        vdir = self.packages_dir / version
        if vdir.is_dir() and any(vdir.glob('*.npk')):
            return vdir
        url = f'https://download.mikrotik.com/routeros/{version}/all_packages-x86-{version}.zip'
        tmp_zip = self.packages_dir / f'.all-{version}.zip.tmp'
        tmp_dir = self.packages_dir / f'.{version}.tmp'
        shutil.rmtree(tmp_dir, ignore_errors=True)
        tmp_dir.mkdir(parents=True, exist_ok=True)
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'MikroTik-Lab/1.0'})
            try:
                with urllib.request.urlopen(req, timeout=45) as resp, tmp_zip.open('wb') as out:
                    shutil.copyfileobj(resp, out, 128 * 1024)
            except urllib.error.HTTPError as exc:
                raise ImageError(f'Архив пакетов all_packages-x86-{version}.zip не найден (HTTP {exc.code})') from exc
            except (OSError, TimeoutError, urllib.error.URLError) as exc:
                raise ImageError(f'Не удалось скачать пакеты {version}: {exc}') from exc
            try:
                with ZipFile(tmp_zip) as archive:
                    for member in archive.infolist():
                        base = Path(member.filename).name
                        if not member.is_dir() and base.endswith('.npk') and re.fullmatch(r'[A-Za-z0-9._-]+\.npk', base):
                            with archive.open(member) as src, (tmp_dir / base).open('wb') as dst:
                                shutil.copyfileobj(src, dst, 128 * 1024)
            except BadZipFile as exc:
                raise ImageError('Повреждён ZIP-архив all_packages') from exc
            if not any(tmp_dir.glob('*.npk')):
                raise ImageError('В архиве all_packages нет .npk файлов')
            shutil.rmtree(vdir, ignore_errors=True)
            tmp_dir.replace(vdir)
            return vdir
        finally:
            tmp_zip.unlink(missing_ok=True)
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def get_package_file(self, version, pkg_name):
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,40}', pkg_name or ''):
            raise ImageError('Некорректное имя пакета RouterOS')
        vdir = self.ensure_extra_packages(version)
        exact = vdir / f'{pkg_name}-{version}.npk'
        if exact.is_file():
            return exact
        for candidate in vdir.glob(f'{pkg_name}-*.npk'):
            if candidate.is_file():
                return candidate
        raise ImageError(f'Пакет {pkg_name} для RouterOS {version} не найден (доступны: {", ".join(p.stem for p in sorted(vdir.glob("*.npk")))})', 404)
