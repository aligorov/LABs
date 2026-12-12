import io
import json
from pathlib import Path
import sqlite3
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

from archive_store import RESTORE, recover_restore
from gateway_bridge import GatewayBridge
from lab import Lab, MAX_SCRIPT, RequestError, RouterRun, write_json
from routeros import RouterConsole, portable_export


class LabAuditTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.state = Path(scratch.name)
        gateway = patch.object(GatewayBridge, '_find_binary', return_value=None)
        gateway.start()
        self.addCleanup(gateway.stop)

    def open_lab(self):
        lab = Lab(self.state, '127.0.0.1', None)
        self.addCleanup(lab.close)
        return lab

    def add_router(self, lab, name):
        lab.add_node({'name': name, 'ports': 2, 'x': 10, 'y': 10})

    def test_settings_and_topology_migrate_once(self):
        (self.state / 'mcp_config.json').write_text(json.dumps({
            'token': 'fixture-for-mcp-test', 'enabled': True, 'require_auth': False,
        }))
        (self.state / 'topology.json').write_text('{"nodes": [], "links": [], "next_id": 9}')
        lab = self.open_lab()
        self.add_router(lab, 'R9')
        self.assertEqual(lab.graph['nodes'][0]['id'], 9)
        self.assertEqual(lab.mcp.get_config()['token'], 'fixture-for-mcp-test')
        self.assertFalse(lab.mcp.update_config(enabled=False)['enabled'])
        rotated = lab.mcp.regenerate_token()['token']
        self.assertNotEqual(rotated, 'fixture-for-mcp-test')
        self.assertEqual(lab.mcp.get_config()['token'], rotated)
        self.assertFalse(lab.mcp.get_config()['enabled'])
        self.assertEqual(lab.store.get('topology')['nodes'][0]['name'], 'R9')
        self.assertEqual(json.loads((self.state / 'topology.json').read_text())['nodes'], [])

    def test_large_scripts_round_trip(self):
        lab = self.open_lab()
        script = '#' + '\u0444' * ((MAX_SCRIPT - 2) // 2) + '\n'
        self.assertEqual(len(script.encode()), MAX_SCRIPT)
        for i in range(1, 13):
            self.add_router(lab, f'R{i}')
            lab.edit_node(i, {'script': script})
        with self.assertRaises(RequestError):
            lab.edit_node(1, {'script': script + '\n'})
        backup = io.BytesIO()
        lab.archive(backup, 'Large topology')
        backup.seek(0)
        with ZipFile(backup) as archive:
            self.assertGreater(archive.getinfo('topology.json').file_size, 512 * 1024)
        backup.seek(0)
        lab.delete_nodes([1, 2])
        lab.restore(backup)
        self.assertEqual([n['script'] for n in lab.graph['nodes']], [script] * 12)
        self.assertEqual(lab.store.get('topology'), lab.graph)
        self.assertFalse((self.state / RESTORE).exists())

    def test_restore_rolls_back_disk_swap_when_database_commit_fails(self):
        lab = self.open_lab()
        self.add_router(lab, 'Original')
        backup = io.BytesIO()
        lab.archive(backup, 'Original')
        backup.seek(0)
        lab.edit_node(1, {'name': 'Current'})
        (lab.runtime / 'fixture').write_text('current runtime')
        with patch.object(lab.store, 'write', side_effect=sqlite3.OperationalError('fixture')):
            with self.assertRaises(sqlite3.OperationalError):
                lab.restore(backup)
        self.assertEqual(lab.graph['nodes'][0]['name'], 'Current')
        self.assertEqual(lab.store.get('topology'), lab.graph)
        self.assertEqual((lab.runtime / 'fixture').read_text(), 'current runtime')

    def test_committed_restore_keeps_the_installed_directory(self):
        transaction = self.state / RESTORE
        transaction.mkdir()
        (transaction / 'previous-run').mkdir()
        run = self.state / 'run'
        run.mkdir()
        (run / 'current').touch()
        write_json(transaction / 'restore-id', 'committed')
        recover_restore(self.state, 'committed')
        self.assertTrue((run / 'current').is_file())
        self.assertFalse(transaction.exists())

    def test_gateway_database_survives_missing_token_file(self):
        with closing(sqlite3.connect(self.state / 'gateway.db')) as db, db:
            db.execute('CREATE TABLE audit_fixture (value TEXT)')
            db.execute("INSERT INTO audit_fixture VALUES ('retained')")
        gateway = GatewayBridge(self.state, self.state)
        self.assertEqual(GatewayBridge(self.state, self.state).token, gateway.token)
        with closing(sqlite3.connect(self.state / 'gateway.db')) as db:
            self.assertEqual(db.execute('SELECT value FROM audit_fixture').fetchone(), ('retained',))

    def test_nonzero_ssh_status_cannot_be_exported_as_rsc(self):
        lab = self.open_lab()
        self.add_router(lab, 'R1')
        self.add_router(lab, 'R2')
        for slot in (1, 2):
            lab.runs[slot] = RouterRun(status='running', process=SimpleNamespace(poll=lambda: None))
            lab.path(slot, 'ready').write_text('fixture')
        self.addCleanup(lab.runs.clear)
        fail = CompletedProcess([], 255, stdout='', stderr='connection refused')
        ok = CompletedProcess([], 0, stdout='/ip route\nadd dst-address=10.77.0.0/16\n', stderr='')
        with patch('mcp_server.run_password_ssh', side_effect=[fail, ok]):
            with ZipFile(io.BytesIO(lab.export_all())) as archive:
                self.assertNotIn('R1-CHR.rsc', archive.namelist())
                self.assertIn(b'connection refused', archive.read('ERROR-1.txt'))
                self.assertIn(b'10.77.0.0/16', archive.read('R2-CHR.rsc'))
        with patch('mcp_server.run_password_ssh', return_value=fail):
            with self.assertRaisesRegex(RequestError, 'connection refused') as error:
                lab.export_all()
        self.assertEqual(error.exception.status, 502)

    def test_batch_uses_normal_start_stop_state_rules(self):
        lab = self.open_lab()
        self.add_router(lab, 'Failed')
        self.add_router(lab, 'Queued')
        lab.runs[1] = RouterRun(status='error')
        lab.runs[2] = RouterRun(status='queued')
        with patch.object(lab.work, 'submit') as submit:
            lab.power_selected([1], 'start')
            self.assertTrue(submit.called)
        lab.power_selected([2], 'stop')
        self.assertTrue(lab.runs[2].cancelled.is_set())


class ExportFilterTests(unittest.TestCase):
    def test_only_lab_objects_and_acl_are_removed(self):
        export = (
            '/ip address\n'
            'add address=10.77.0.15/24 interface=lab-mgmt comment=lab-web\n'
            '/ip route\n'
            'add dst-address=10.77.0.0/16 comment="keep lab-web as a comment"\n'
            '/ip service\n'
            'set ssh address=10.77.0.2/32,192.0.2.0/24 port=2222\n'
        )
        fixed = '\n'.join(portable_export(export))
        self.assertNotIn('10.77.0.15/24', fixed)
        self.assertIn('add dst-address=10.77.0.0/16 comment="keep lab-web as a comment"', fixed)
        self.assertIn('set ssh address=192.0.2.0/24 port=2222', fixed)

    def test_import_completion_prefix_cannot_appear_in_echo(self):
        console = RouterConsole.__new__(RouterConsole)
        console.run = Mock(return_value='LAB-IMPORT-RESULT=ok\n')
        console.import_rsc('lab-start.rsc')
        args, kwargs = console.run.call_args
        self.assertNotIn(kwargs['result_prefix'].decode(), args[0])
from contextlib import closing
