import io
import json
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from fabric import TestPc, apply_pc_network, pc_command
from gateway_bridge import GatewayBridge
from lab import Lab, RequestError, RouterRun


class LabLogicTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        with patch.object(GatewayBridge, '_find_binary', return_value=None):
            self.lab = Lab(Path(scratch.name), '127.0.0.1', None)
        self.addCleanup(self.lab.close)

    def test_notes_round_trip(self):
        note = self.lab.add_note({'text': 'Initial text', 'x': 10, 'y': 20})
        self.lab.edit_note(note['id'], {'text': 'Edited text', 'color': 'green'})
        self.assertEqual(self.lab.store.get('topology')['notes'], [
            {**note, 'text': 'Edited text', 'color': 'green'},
        ])
        self.lab.delete_note(note['id'])
        self.assertEqual(self.lab.store.get('topology')['notes'], [])

    def test_qemu_add_saves_selected_image_and_resources(self):
        with patch.object(self.lab.images, 'get_image_path', return_value=Path('fixture.qcow2')) as image:
            self.lab.add_node({
                'name': 'VM1', 'kind': 'qemu', 'ports': 16, 'x': 10, 'y': 20,
                'image': 'fixture', 'ram': 2048, 'cpus': 4,
            })
        image.assert_called_once_with('fixture', kind='qemu')
        self.assertEqual(self.lab.lookup(1)['image'], 'fixture')
        self.assertEqual(self.lab.lookup(1)['ram'], 2048)
        self.assertEqual(self.lab.lookup(1)['cpus'], 4)
        self.lab.add_node({'name': 'PC1', 'kind': 'pc', 'ports': 1, 'x': 10, 'y': 20, 'mgmtVlan': 10})
        self.assertEqual(self.lab.lookup(2)['mgmtVlan'], 10)

    def test_qemu_boot_places_all_ports_without_pci_conflicts(self):
        node = {'id': 1, 'name': 'VM1', 'kind': 'qemu', 'ports': list(range(1, 55)), 'image': 'fixture'}
        run = RouterRun(kind='qemu')
        process = Mock()
        process.poll.return_value = None
        self.lab.path(1, 'qcow2').touch()
        with patch.object(self.lab.fabric, 'listen', return_value=list(range(10001, 10055))), \
             patch.object(self.lab.fabric, 'open_web_ports', return_value=None), \
             patch.object(self.lab, 'backing_path', return_value=None), \
             patch.object(self.lab.images, 'get_image_path', side_effect=AssertionError('autonomous disk')), \
             patch.object(self.lab, 'wait_for'), patch('lab.subprocess.Popen', return_value=process) as popen:
            self.lab.boot_qemu(node, run)
        self.addCleanup(self.lab.children.discard, process)
        args = popen.call_args.args[0]
        devices = [args[index + 1] for index, arg in enumerate(args) if arg == '-device']
        positions = set()
        for device in devices:
            props = dict(part.split('=', 1) for part in device.split(',')[1:])
            if not props.get('id', '').startswith('nic'):
                continue
            addr = int(props['addr'], 16)
            self.assertLess(addr, 32)
            self.assertNotIn((props['bus'], addr), positions)
            positions.add((props['bus'], addr))
        self.assertEqual(len(positions), 55)
        self.assertIn(('pci.0', 24), positions)
        self.assertIn(('br1', 31), positions)
        self.assertIn(('br2', 8), positions)

    def test_clone_preserves_group_node_and_link_settings(self):
        group = self.lab.add_group({'name': 'Room', 'x': 100, 'y': 100})
        self.lab.edit_group(group['id'], {'kind': 'rack', 'rackUnits': 42, 'expanded': True})
        with patch.object(self.lab.images, 'get_image_path', return_value=Path('fixture.qcow2')):
            self.lab.add_node({
                'name': 'VM1', 'kind': 'qemu', 'ports': 1, 'x': 10, 'y': 20, 'groupId': group['id'],
                'image': 'fixture', 'nicDriver': 'e1000', 'mgmtVlan': 15,
            })
        self.lab.add_node({
            'name': 'PC1', 'kind': 'pc', 'ports': 2, 'x': 10, 'y': 20, 'groupId': group['id'],
        })
        self.lab.update_link({'a': [1, 1], 'b': [2, 2]})
        link = self.lab.graph['links'][0]
        self.lab.update_link_state(link['id'], {'disabled': True, 'delayMs': 20})
        self.lab.update_link_meta(link['id'], {'label': 'Office'})
        clone = self.lab.clone_group(group['id'], {'name': 'New room'})
        self.assertEqual((clone['kind'], clone['rackUnits'], clone['expanded']), ('rack', 42, True))
        vm = self.lab.lookup(3)
        self.assertEqual((vm['image'], vm['nicDriver'], vm['mgmtVlan']), ('fixture', 'e1000', 15))
        self.assertEqual(vm['groupId'], clone['id'])
        self.assertEqual(self.lab.graph['links'][-1], {
            **self.lab.graph['links'][0], 'id': self.lab.graph['links'][-1]['id'], 'a': [3, 1], 'b': [4, 2],
        })

    def test_disk_snapshot_dispatches_and_reads_machine_output(self):
        self.lab.add_node({'name': 'VM1', 'kind': 'qemu', 'ports': 1, 'x': 10, 'y': 20})
        self.assertEqual(self.lab.list_node_snapshots(1), {'hasDisk': False, 'snapshots': []})
        self.lab.path(1, 'qcow2').touch()
        data = json.dumps({'snapshots': [{'id': '1', 'name': 'before', 'vm-state-size': 0, 'date-sec': 1700000000}]})
        with patch('config_export.subprocess.run', side_effect=[
            CompletedProcess([], 0, '', ''),
            CompletedProcess([], 0, data, ''),
        ]) as qemu_img:
            result = self.lab.manage_node_snapshot(1, 'create', 'before')
        self.assertEqual(result['snapshots'][0]['tag'], 'before')
        self.assertEqual(qemu_img.call_args_list[0].args[0][1:4], ['snapshot', '-c', 'before'])
        self.lab.runs[1] = RouterRun(kind='qemu', status='starting')
        self.addCleanup(self.lab.runs.clear)
        with self.assertRaises(RequestError) as error:
            self.lab.manage_node_snapshot(1, 'apply', 'before')
        self.assertEqual(error.exception.status, 409)

    def test_pc_boot_passes_every_listener_and_mac(self):
        node = {'id': 1, 'name': 'PC1', 'kind': 'pc', 'ports': [1, 3, 4]}
        run = RouterRun(kind='pc')
        with patch.object(self.lab.fabric, 'listen', return_value=[10101, 10103, 10104]), patch('lab.TestPc') as pc:
            self.lab.boot_pc(node, run)
        self.addCleanup(self.lab.children.discard, run.process)
        self.assertEqual(run.status, 'running')
        self.assertEqual(pc.call_args.args[0], [(10101, self.lab.mac(1, 1)),
                                                (10103, self.lab.mac(1, 3)),
                                                (10104, self.lab.mac(1, 4))])


class PcInterfaceTests(unittest.TestCase):
    def test_worker_receives_every_connected_socket(self):
        sockets = []
        for fd in (31, 32, 33):
            connection = Mock()
            connection.__enter__ = Mock(return_value=connection)
            connection.__exit__ = Mock()
            connection.fileno.return_value = fd
            sockets.append(connection)
        process = SimpleNamespace(poll=lambda: 0)
        endpoints = [(10001 + index, f'52:54:00:00:01:0{index + 1}') for index in range(3)]
        with patch('fabric.socket.create_connection', side_effect=sockets), \
             patch('fabric.subprocess.Popen', return_value=process) as popen:
            pc = TestPc(endpoints, {'mode': 'dhcp'}, None)
        self.addCleanup(pc.close)
        args = popen.call_args.args[0]
        self.assertEqual(json.loads(args[-4]), [[fd, mac] for fd, (_, mac) in zip((31, 32, 33), endpoints)])
        self.assertEqual(popen.call_args.kwargs['pass_fds'][1:], (31, 32, 33))

    def test_secondary_dhcp_updates_address_without_replacing_primary_settings(self):
        dns = io.StringIO('nameserver 192.0.2.1\n')
        with patch('fabric.pc_ip') as ip:
            apply_pc_network({'address': '198.51.100.10/24', 'gateway': '198.51.100.1',
                              'dns': '198.51.100.1'}, dns, 'eth1')
        self.assertEqual(ip.call_args_list[0].args, ('-4', 'address', 'flush', 'dev', 'eth1'))
        self.assertEqual(ip.call_args_list[1].args, ('address', 'add', '198.51.100.10/24', 'dev', 'eth1'))
        self.assertEqual(ip.call_count, 2)
        self.assertEqual(dns.getvalue(), 'nameserver 192.0.2.1\n')
        with patch('fabric.acquire_pc_lease') as dhcp:
            pc_command('dhcp eth1', {'mode': 'static'}, {'eth0': b'primary', 'eth1': b'secondary'}, dns)
        dhcp.assert_called_once_with(b'secondary', dns, 'eth1')


if __name__ == '__main__':
    unittest.main()
