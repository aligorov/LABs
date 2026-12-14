"""Storage regression tests use disposable databases, never the installed service."""
import errno
import io
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from archive_store import ArchiveError
from gateway_bridge import GatewayBridge
from lab import Lab, RequestError
from runtime_store import recover_disks
from template_store import KEY, import_templates, prepare_upgrade


class StorageTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.state = Path(scratch.name)
        gateway = patch.object(GatewayBridge, '_find_binary', return_value=None)
        gateway.start()
        self.addCleanup(gateway.stop)
        self.lab = self.open_lab(self.state)

    def open_lab(self, state):
        lab = Lab(state, '127.0.0.1', None)
        self.addCleanup(lab.close)
        return lab

    def add(self, kind='router', name='R1'):
        self.lab.add_node(dict(name=name, kind=kind, ports=1, x=5, y=10))

    def test_change_image_preserves_disk_on_validation_and_database_failure(self):
        self.add()
        disk = self.lab.path(1, 'qcow2')
        disk.write_bytes(b'old disk')
        ready = self.lab.path(1, 'ready')
        ready.write_bytes(b'old marker')
        old = self.lab.store.get('topology')
        options = {'image': 'chr-next', 'recreateDisk': True}
        with patch.object(self.lab.images, 'get_image_path', return_value=Path('chr-next.img')):
            with self.assertRaises(RequestError):
                self.lab.edit_node(1, {**options, 'cpus': 3})
            self.assertTrue(disk.exists())
            with patch.object(self.lab.store, 'write', side_effect=sqlite3.OperationalError('fixture')):
                with self.assertRaises(sqlite3.OperationalError):
                    self.lab.edit_node(1, options)
            self.assertEqual(self.lab.store.get('topology'), old)
            self.assertEqual(disk.read_bytes(), b'old disk')
            self.assertEqual(ready.read_bytes(), b'old marker')
            self.lab.edit_node(1, options)
            self.assertFalse(disk.exists())
            self.assertFalse(ready.exists())
            self.assertEqual(self.lab.lookup(1)['image'], 'chr-next')
            self.assertEqual(next((self.state / 'recovery').glob('*/1.qcow2')).read_bytes(), b'old disk')

    def test_legacy_archive_requires_confirmation_and_bad_catalog_is_ignored(self):
        self.add()
        legacy = io.BytesIO()
        with ZipFile(legacy, 'w') as z:
            z.writestr('manifest.json', json.dumps(dict(version=1, created='2026-01-01T12:00:00+00:00', name='old')))
            z.writestr('topology.json', json.dumps(dict(nodes=[], links=[], next_id=1)))
        with self.assertRaisesRegex(RequestError, 'архив') as err:
            self.lab.restore(legacy)
        self.assertEqual(err.exception.status, 409)
        self.assertEqual(self.lab.lookup(1)['name'], 'R1')
        self.lab.restore(legacy, allow_legacy=True)
        self.assertEqual(self.lab.graph['nodes'], [])
        self.lab.configuration_path('0' * 24).write_bytes(b'broken')
        self.assertEqual(self.lab.list_configurations()['configurations'], [])

    def test_missing_disk_or_altered_topology_rejected_before_swap(self):
        self.add()
        backup = io.BytesIO()
        self.lab.archive(backup, 'QA')
        with ZipFile(backup) as z:
            manifest = json.loads(z.read('manifest.json'))
            topology = z.read('topology.json')
        self.assertEqual(manifest['version'], 2)
        for altered in (False, True):
            invalid = io.BytesIO()
            with ZipFile(invalid, 'w') as z:
                if not altered:
                    manifest['files']['run/1.qcow2'] = {'size': 1024, 'sha256': '0' * 64}
                else:
                    manifest['files'].pop('run/1.qcow2')
                z.writestr('manifest.json', json.dumps(manifest))
                z.writestr('topology.json', topology.replace(b'R1', b'R2') if altered else topology)
            with self.assertRaises(ArchiveError):
                self.lab.restore(invalid)
            self.assertEqual(self.lab.lookup(1)['name'], 'R1')

    def test_out_of_space_before_runtime_swap_preserves_live_project(self):
        self.add()
        backup = io.BytesIO()
        self.lab.archive(backup, 'Before')
        self.lab.edit_node(1, {'name': 'After'})
        original = self.lab.path(1, 'qcow2')
        original.write_bytes(b'do not replace')
        before = self.lab.store.get('topology')
        with patch('lab.sync_directory', side_effect=OSError(errno.ENOSPC, 'full')):
            with self.assertRaises(OSError):
                self.lab.restore(backup)
        self.assertEqual(self.lab.graph, before)
        self.assertEqual(self.lab.store.get('topology'), before)
        self.assertEqual(original.read_bytes(), b'do not replace')
        self.assertFalse((self.state / '.restore-lab').exists())

    def test_staged_upgrade_imports_templates_and_refuses_conflicts(self):
        previous = self.state / 'old'
        release = self.state / 'new'
        (previous / 'configs').mkdir(parents=True)
        release.mkdir()
        template = previous / 'configs/site.rsc'
        template.write_bytes('# Ветка\r\n'.encode())
        self.lab.store.set('topology', {'nodes': [{'config': 'site.rsc'}]})
        prepare_upgrade(self.state, previous, release, '')
        staged = release / 'configs/site.rsc'
        self.assertEqual(staged.read_bytes(), template.read_bytes())
        self.assertIsNone(self.lab.store.get(KEY))
        staged.write_text('# other')
        with self.assertRaisesRegex(ValueError, 'Конфликт'):
            prepare_upgrade(self.state, previous, release, '')
        self.assertTrue(template.exists())
        staged.unlink()
        with self.assertRaisesRegex(ValueError, 'site.rsc'):
            prepare_upgrade(self.state, release, release, '')
        catalog = import_templates(self.lab.store, previous / 'configs')
        template.unlink()
        self.assertEqual(import_templates(self.lab.store, previous / 'configs'), catalog)
        self.assertEqual(catalog['site.rsc'], '# Ветка\r\n')

    def test_enterprise_preflight_checks_all_references(self):
        repo = Path(__file__).resolve().parents[1]
        release = self.state / 'release'
        (release / 'examples').mkdir(parents=True)
        path = 'examples/enterprise-21-topology.json'
        shutil.copyfile(repo / path, release / path)
        with self.assertRaisesRegex(ValueError, 'isp1.rsc'):
            prepare_upgrade(self.state / 'fresh', self.state / 'previous', release, 'enterprise')
        self.assertFalse((self.state / 'fresh/lab.db').exists())

    def test_templates_travel_with_archive_and_commit_with_topology(self):
        source = self.state / 'configs'
        source.mkdir()
        content = '# local\r\n# данные\r\n'
        (source / 'router.rsc').write_bytes(content.encode())
        (source / 'unused.rsc').write_text('# unused')
        self.lab.templates = import_templates(self.lab.store, source)
        self.lab.add_node(dict(kind='router', name='Router', config='router.rsc', ports=2, x=0, y=0))
        archive = io.BytesIO()
        self.lab.archive(archive, 'templates')
        with ZipFile(archive) as z:
            self.assertEqual(z.read('configs/router.rsc'), content.encode())
            self.assertNotIn('configs/unused.rsc', z.namelist())
        target = self.open_lab(self.state / 'fresh')
        target.templates = {'router.rsc': '# other'}
        with self.assertRaisesRegex(ArchiveError, 'Конфликт'):
            target.restore(archive)
        self.assertFalse(target.graph['nodes'])
        target.templates = {}
        write = target.store.write

        def fail_template(db, key, data):
            if key == KEY:
                raise sqlite3.OperationalError('fixture')
            write(db, key, data)
        with patch.object(target.store, 'write', side_effect=fail_template):
            with self.assertRaises(sqlite3.OperationalError):
                target.restore(archive)
        self.assertFalse(target.graph['nodes'] or target.templates or target.store.get(KEY))
        self.assertFalse(target.store.get('topology')['nodes'])
        target.restore(archive)
        self.assertEqual(target.lookup(1)['config'], 'router.rsc')
        self.assertEqual(target.store.get(KEY), {'router.rsc': content})
        self.assertEqual(target.list_configs(), [{'name': 'router.rsc', 'size': len(content.encode())}])

    def test_interrupted_disk_retirement_can_be_retried_after_commit(self):
        self.add()
        self.lab.path(1, 'qcow2').write_bytes(b'old')
        rename = Path.rename

        def fail_final(path, target):
            if path.name.startswith('.pending-'):
                raise OSError('fixture')
            return rename(path, target)
        with patch.object(Path, 'rename', fail_final), self.assertLogs(level='WARNING'):
            self.lab.delete_nodes([1])
        self.assertEqual(self.lab.graph, self.lab.store.get('topology'))
        self.assertEqual(self.lab.graph['nodes'], [])
        recover_disks(self.state, self.lab.store.get('disk_commit'))
        recovery = self.state / 'recovery'
        self.assertEqual((recovery / self.lab.store.get('disk_commit') / '1.qcow2').read_bytes(), b'old')
        uncommitted = recovery / '.pending-aborted'
        uncommitted.mkdir()
        (uncommitted / '2.qcow2').write_bytes(b'current')
        recover_disks(self.state, self.lab.store.get('disk_commit'))
        self.assertEqual(self.lab.path(2, 'qcow2').read_bytes(), b'current')

    def test_reuse_slot_without_inheriting_removed_disk(self):
        for i in range(500):
            self.add('qemu', 'VM')
            slot = self.lab.graph['nodes'][0]['id']
            self.assertFalse(self.lab.path(slot, 'qcow2').exists())
            if i == 0:
                self.lab.path(slot, 'qcow2').write_bytes(b'old')
            self.lab.delete_nodes([slot])
        self.assertEqual(next((self.state / 'recovery').glob('*/1.qcow2')).read_bytes(), b'old')

    @unittest.skipUnless(shutil.which('qemu-img'), 'Requires qemu-img')
    def test_mixed_archive_preserves_backed_snapshots_and_large_qemu(self):
        def img(*args):
            return subprocess.check_output(['qemu-img', *map(str, args)], timeout=30)
        self.add('qemu', 'VM')
        self.add()
        for slot, size in ((1, '2G'), (2, '128M')):
            base = self.state / f'original-{slot}.img'
            img('create', '-q', '-f', 'raw', base, size)
            with base.open('r+b') as f:
                f.write(b'base content')
            disk = self.lab.path(slot, 'qcow2')
            img('create', '-q', '-f', 'qcow2', '-F', 'raw', '-b', base, disk)
            img('snapshot', '-c', 'before', disk)
        self.lab.path(2, 'ready').write_text('1' * 24)
        backup = io.BytesIO()
        self.lab.archive(backup, 'mixed')
        for slot in (1, 2):
            (self.state / f'original-{slot}.img').unlink()
        target = self.open_lab(self.state / 'clean')
        target.restore(backup)
        for slot in (1, 2):
            disk = target.path(slot, 'qcow2')
            img('check', '-q', disk)
            self.assertIn(b'before', img('snapshot', '-l', disk))
            img('snapshot', '-a', 'before', disk)
            raw = self.state / 'sample.img'
            img('dd', '-f', 'qcow2', '-O', 'raw', 'bs=512', 'count=1', f'if={disk}', f'of={raw}')
            self.assertTrue(raw.read_bytes().startswith(b'base content'))
        second = io.BytesIO()
        target.archive(second, 'again')
        target.restore(second)
        self.assertIn(b'before', img('snapshot', '-l', target.path(1, 'qcow2')))
