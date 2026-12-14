"""Regression coverage for shared data, guest views and local MCP calls."""
from copy import deepcopy
import json
import os
import subprocess
import sys
from urllib.error import HTTPError
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from auth_notify import AuthError
from capsman import get_wifi_state
from design_engine import build_design_bom, generate_node_cli, run_design_audit
from gateway_bridge import GatewayBridge
from images import ImageError, ImageManager
from lab import Lab, RequestError, RouterRun


class ConsistencyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with patch.object(GatewayBridge, '_find_binary', return_value=None):
            self.lab = Lab(Path(tmp.name), '127.0.0.1', None)
        self.addCleanup(self.lab.close)

    def add(self, name, kind='router', **fields):
        self.lab.add_node(dict(name=name, kind=kind, x=0, y=0, ports=1, **fields))

    def tool(self, name, **params):
        result = self.lab.mcp._call_tool(name, params, user_role='engineer')
        self.assertFalse(result.get('isError'), result)
        return json.loads(result['content'][0]['text'])

    def test_clone_renames_only_names(self):
        script = '# 192.168.11.1/24 VLAN 101\n'
        group = self.lab.add_group(dict(name='Room 1', comment='Room 1'))
        self.add('R1', groupId=group['id'], script=script, comment='VLAN 101')
        clone = self.lab.clone_group(group['id'], {})
        self.assertEqual(clone['name'], 'Room 2')
        self.assertEqual(clone['comment'], 'Room 1')
        self.assertEqual(self.lab.lookup(2)['name'], 'R2')
        self.assertEqual(self.lab.lookup(2)['comment'], 'VLAN 101')
        self.assertEqual(self.lab.lookup(2)['script'], script)

    def test_no_label_noise_in_config_diff(self):
        self.add('R1', comment='Different')
        self.add('R2')
        with patch.object(self.lab, 'status', return_value='running'), \
                patch.object(self.lab, 'credentials', return_value=dict(username='', password='')), \
                patch.object(self.lab.mcp, '_ssh_exec', return_value='/system note\nset note="demo"') as ssh:
            self.assertTrue(self.lab.compare_configs(1, 2)['identical'])
            ssh.side_effect = ['/system note\nset note="A"', '/system note\nset note="B"']
            self.assertFalse(self.lab.compare_configs(1, 2)['identical'])

    def test_mcp_creates_nodes_and_links_as_one_change(self):
        self.tool('lab_manage_node', action='add', data=dict(name='R', ports=1, x=1, y=1, script='# script'))
        self.assertEqual(self.lab.lookup(1)['script'], '# script')
        self.add('Other')
        params = dict(action='add', a=dict(node=1, port=1), b=dict(node=2, port=1))
        failed = self.lab.mcp._call_tool('lab_manage_link', {**params, 'data': dict(lengthM=-2)})
        self.assertTrue(failed['isError'])
        self.assertEqual(self.lab.graph['links'], [])
        link = self.tool('lab_manage_link', **params, data=dict(label='cable', lengthM=2, disabled=True))['link']
        self.assertEqual(link, self.lab.store.get('topology')['links'][0])
        self.assertEqual((link['label'], link['lengthM'], link['disabled']), ('cable', 2, True))
        rejected = self.lab.mcp._call_tool('lab_manage_link', dict(
            action='update', link_id=link['id'], data=dict(lengthM=-1, disabled=False)))
        self.assertTrue(rejected['isError'])
        self.assertEqual(self.lab.graph['links'][0], link)

    def test_mcp_mounts_and_bom_uses_overridden_height(self):
        self.add('Desktop', 'pc')
        rack = self.tool('lab_manage_groups_notes', action='add_group', data={'name': 'Room', 'rackUnits': 12})
        gid = rack['group']['id']
        self.assertEqual(self.lab.rack_view()['racks'][0]['rackUnits'], 12)
        self.tool('lab_racks', action='mount', rackId=gid, nodeId=1, rackHeight=2, rackUnit=4)
        self.assertEqual(self.lab.rack_view()['racks'][0]['usedUnits'], 2)
        self.assertEqual(build_design_bom(self.lab.graph)['totals']['rackUnits'], 2)
        self.assertEqual(run_design_audit(self.lab.graph)['rackSummary'][0]['usedUnits'], 2)
        self.tool('lab_racks', action='unmount', rackId=gid, nodeId=1)
        self.assertEqual(self.lab.rack_view()['racks'][0]['usedUnits'], 0)

    def test_sync_stopped_merges_vlan_metadata(self):
        self.add('R', script='# unrelated', vlans=[dict(id=25, name='Project', subnet='10.0.0.0/24', comment='Keep')])
        before = deepcopy(self.lab.lookup(1)['vlans'])
        self.tool('lab_sync_from_router', router=1)
        self.assertEqual(self.lab.lookup(1)['vlans'], before)
        self.lab.edit_node(1, {'script': '/interface vlan add interface=br name=vlan30 vlan-id=30\n'})
        self.tool('lab_sync_from_router', router=1)
        self.assertEqual(self.lab.lookup(1)['vlans'][0], before[0])
        self.assertEqual([v['id'] for v in self.lab.lookup(1)['vlans']], [25, 30])

    def test_rejected_real_edit_never_leaks_into_next_save(self):
        real = self.lab.real
        real.add_node({'name': 'Original'})
        with self.assertRaises(AuthError):
            real.edit_node(1, {'name': 'Wrong', 'mgmtIp': 'invalid'})
        self.assertEqual(real.get_graph()['nodes'][0]['name'], 'Original')
        with patch.object(real.store, 'set', side_effect=sqlite3.OperationalError('fixture')):
            with self.assertRaises(sqlite3.OperationalError):
                real.edit_node(1, {'name': 'Wrong2'})
        real.add_group({'name': 'Another'})
        self.assertEqual(real.store.get('real_graph')['nodes'][0]['name'], 'Original')

    def test_rejected_profile_edit_preserves_profile_and_session(self):
        auth = self.lab.auth
        actor, _, _ = auth.setup_initial_admin('testadmin', 'fixture-only')
        profile = auth.create_user(dict(username='second', role='viewer', password='fixture-only'))
        auth.login('second', 'fixture-only')
        before = deepcopy(auth.sessions)
        with self.assertRaises(AuthError):
            auth.update_user(profile['id'], {'disabled': True, 'displayName': 'Wrong', 'email': 'bad'}, actor)
        self.assertEqual(auth.sessions, before)
        self.assertEqual(self.lab.store.get('auth_sessions'), before)
        self.assertEqual(auth.list_users()[-1], {**profile, 'lastLogin': auth.list_users()[-1]['lastLogin']})

    def test_bad_links_rejected_in_all_workspaces(self):
        self.add('A')
        self.lab.real.add_node(dict(name='A', ports=1))
        self.lab.ws.personal_add_node('id', dict(name='A', ports=1))
        for data in ({'a': [1, 1], 'b': [2, 1]}, {'a': [1, 4], 'b': [2, 1]}, {'a': [1, True], 'b': [2, 1]}):
            with self.assertRaises(RequestError):
                self.lab.update_link(data)
            with self.assertRaises(AuthError):
                self.lab.real.add_link(data)
            with self.assertRaises(AuthError):
                self.lab.ws.personal_add_link('id', data)
        self.assertEqual(self.lab.real.get_graph()['links'], [])
        self.assertEqual(self.lab.ws.get_user_graph('id')['links'], [])

    def test_project_link_state_and_missing_deletions(self):
        for kind in ('real', 'personal'):
            target = self.lab.real if kind == 'real' else self.lab.ws
            prefix = '' if kind == 'real' else 'personal_'
            def call(method, *args):
                func = getattr(target, prefix + method)
                return func(*args) if not prefix else func('demo', *args)
            for name in ('A', 'B'):
                call('add_node', dict(name=name, ports=1))
            snap = call('add_link', {'a': [1, 1], 'b': [2, 1]})
            lid = snap['links'][0]['id']
            with self.assertRaises(AuthError):
                call('edit_link', lid, {'disabled': 'false'})
            self.assertTrue(call('edit_link', lid, {'disabled': True})['links'][0]['disabled'])
            self.assertNotIn('disabled', call('edit_link', lid, {'disabled': False})['links'][0])
            call('delete_link', lid)
            with self.assertRaises(AuthError) as missing:
                call('delete_link', lid)
            self.assertEqual(missing.exception.status, 404)

    def test_share_changes_are_atomic_on_database_error(self):
        ws = self.lab.ws
        owner = dict(id='test', username='demo', role='admin')
        data = dict(scope='shared', permission='comment')
        token = ws.create_share(owner, data)['token']
        cid = ws.add_share_comment(token, {'text': 'saved'})['id']
        before = deepcopy(ws.shares)
        with patch.object(ws.store, 'set', side_effect=sqlite3.OperationalError('fixture')):
            for action in (lambda: ws.create_share(owner, data),
                           lambda: ws.add_share_comment(token, {'text': 'unsaved'}),
                           lambda: ws.update_share_comment(token, cid, {'resolved': True}, owner),
                           lambda: ws.delete_share_comment(token, cid, owner),
                           lambda: ws.delete_share(token, owner)):
                with self.assertRaises(sqlite3.OperationalError):
                    action()
                self.assertEqual(ws.shares, before)
        self.assertEqual(ws.store.get('share_links'), before)

    def test_only_compatible_images_can_be_selected(self):
        images = self.lab.images
        for key, vendor, ext in [('chr-test', 'chr', 'img'), ('debian-12', 'debian', 'qcow2')]:
            (images.directory / f'{key}.{ext}').write_bytes(b'test')
            images._write_metadata(key, {'vendor': vendor})
        images.set_default('chr-test')
        with self.assertRaises(ImageError):
            images.set_default('debian-12')
        with self.assertRaises(ImageError):
            self.add('R1', image='debian-12')
        with self.assertRaises(ImageError):
            self.add('VM', 'qemu', image='chr-test')
        images.delete_image('chr-test')
        self.assertIsNone(images.default_image_id())
        self.assertIsNone(images._read_settings().get('default'))
        self.add('R2')
        self.assertNotIn('image', self.lab.lookup(1))

    def test_image_removal_recovery_before_and_after_sqlite_commit(self):
        images = self.lab.images
        img = images.directory / 'chr-recovery.img'
        img.write_bytes(b'fixture disk')
        images._write_metadata(img.stem, {'vendor': 'chr'})
        images.set_default(img.stem)
        self.assertEqual(images.default_image_id(), img.stem)
        pending = img.with_name(f'.{img.name}.removing')
        img.rename(pending)
        images = ImageManager(self.lab.state, store=self.lab.store)
        self.assertEqual(img.read_bytes(), b'fixture disk')
        self.assertEqual(images.default_image_id(), img.stem)
        with patch.object(images.store, 'write', side_effect=sqlite3.OperationalError('fixture')):
            with self.assertRaises(sqlite3.OperationalError):
                images.delete_image(img.stem)
        self.assertEqual(img.read_bytes(), b'fixture disk')
        with patch.object(Path, 'unlink', side_effect=OSError('fixture')):
            images.delete_image(img.stem)
        self.assertTrue(pending.exists())
        self.assertIsNone(images.default_image_id())
        with patch('images.time.monotonic', return_value=images._default_id_cache[0] + 5):
            self.assertIsNone(images.default_image_id())
        images = ImageManager(self.lab.state, store=self.lab.store)
        self.assertFalse(img.exists() or pending.exists())
        self.assertIsNone(images.default_image_id())

    def test_guest_status_and_unsupported_generated_config(self):
        self.add('PC', 'pc')
        share = self.lab.ws.create_share({'id': 'id', 'username': 'owner'}, dict(scope='shared'))
        snap = self.lab.ws.get_shared_view(share['token'], self.lab.guest_graph)
        self.assertEqual(snap['lab']['nodes'][0]['status'], 'stopped')
        self.add('UPS', 'device', model='infra-ups-3000')
        for slot in (1, 2):
            with self.assertRaises(ValueError):
                generate_node_cli(self.lab.graph, slot)

    def test_gateway_delete_retry_and_dead_process(self):
        bridge = self.lab.gateway
        bridge.process = MagicMock()
        bridge.process.poll.return_value = None
        bridge.ready = True
        bridge.last_routers = {'old': {}}
        with patch.object(bridge, '_http_json', side_effect=[TimeoutError(), ({}, None)]) as request:
            bridge.sync_routers({})
            self.assertIn('old', bridge.last_routers)
            bridge.sync_routers({})
            self.assertEqual(request.call_count, 2)
            self.assertEqual(bridge.last_routers, {})
        bridge.process.poll.return_value = 3
        self.assertFalse(bridge.is_ready())

    def test_gateway_forgets_only_successful_deletes_and_retries_changed_routers(self):
        bridge = self.lab.gateway
        bridge.process = MagicMock()
        bridge.process.poll.return_value = None
        bridge.ready = True
        router = {'http_port': 1, 'api_port': 2, 'password': 'fixture'}
        with patch.object(bridge, '_http_json', return_value=({}, None)):
            bridge.sync_routers({'R': router})
        self.assertEqual(bridge.store.get('gateway_managed_ids'), ['R'])
        bridge.process.poll.return_value = 1
        self.assertFalse(bridge.is_ready())
        bridge.process.poll.return_value = None
        bridge.ready = True
        bridge.last_routers = dict.fromkeys(bridge.store.get('gateway_managed_ids'))
        with patch.object(bridge, '_http_json', side_effect=[({}, None), HTTPError('', 404, '', {}, None)]) as request:
            bridge.sync_routers({'R': router})
            bridge.sync_routers({})
            self.assertEqual([call.args[1] for call in request.call_args_list], ['POST', 'DELETE'])
        self.assertEqual(bridge.store.get('gateway_managed_ids'), [])

    def test_cli_refuses_to_change_active_lab(self):
        cmd = [sys.executable, '-B', str(Path(__file__).resolve().parents[1] / 'lab.py'),
               '--state', str(self.lab.state), '--reset-admin', 'fixture']
        result = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=10)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Остановите сервис', result.stderr)
        self.assertEqual(self.lab.store.get('auth_users'), [])

    def test_monitor_uses_transient_file_and_closes_it_on_timeout(self):
        fds = []

        def child(cmd, **kwargs):
            self.assertNotIn('env', kwargs)
            self.assertNotIn('fixture-password', cmd)
            fd, = kwargs['pass_fds']
            fds.append(fd)
            self.assertEqual(os.read(fd, 64), b'fixture-password\n')
            if len(fds) == 1:
                return subprocess.CompletedProcess(cmd, 0, 'OK', '')
            raise subprocess.TimeoutExpired(cmd, kwargs['timeout'])

        with patch('mcp_server.subprocess.run', side_effect=child):
            acc = {'host': 'fixture.invalid', 'password': 'fixture-password'}
            self.assertEqual(self.lab.real._mikrotik_ssh(acc, 'fixture'), 'OK')
            with self.assertRaises(subprocess.TimeoutExpired):
                self.lab.real._mikrotik_ssh(acc, 'fixture')
        for fd in fds:
            with self.assertRaises(OSError):
                os.fstat(fd)

    def test_real_graph_and_notifications_roll_back_on_write_failure(self):
        real = self.lab.real
        real.add_node({'name': 'Original'})
        original = real.get_graph()
        with patch.object(real.store, 'set', side_effect=sqlite3.OperationalError('fixture')):
            for operation in (lambda: real.add_node({'name': 'Rejected'}),
                              lambda: real.move_nodes([dict(id=1, x=4, y=5)]),
                              lambda: real.delete_nodes([1]), lambda: real.add_group(dict(name='Rejected'))):
                with self.assertRaises(sqlite3.OperationalError):
                    operation()
                self.assertEqual(real.get_graph(), original)
            with self.assertRaises(sqlite3.OperationalError):
                self.lab.notifier.update_config({'smtp': {'host': 'fixture.invalid'}})
        self.assertEqual(self.lab.notifier.config, self.lab.store.get('notifications'))

    def test_wifi_partial_failures_visible(self):
        def request(*args):
            if args[4] == 'interface/wifi/cap':
                raise RuntimeError('fixture')
            return []
        result = get_wifi_state(request, 1, '', '')
        self.assertIn('interface/wifi/cap', result['errors'])
        self.assertEqual(result['radios'], [])

    def test_console_and_https_probe(self):
        self.add('R1')
        console = MagicMock()
        console.token = 'fixture'
        self.lab.runs[1] = RouterRun(status='running', process=MagicMock(), console=console)
        self.lab.runs[1].process.poll.return_value = None
        self.addCleanup(self.lab.runs.clear)
        self.lab.console_session(1, {'token': 'fixture', 'input': 'YQ=='}, 'PATCH')
        console.exchange.assert_called_once_with(b'a')
        with patch('lab.socket.create_connection'), patch('lab.ssl.SSLContext') as ctx:
            ctx.return_value.wrap_socket.return_value.__enter__.return_value.recv.return_value = b'HTTP/1.1 200 OK'
            self.assertTrue(self.lab.probe(1, 'https'))
