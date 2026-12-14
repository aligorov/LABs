import time
import unittest
from copy import deepcopy
from unittest import mock

from auth_notify import AuthError
from real_discovery import connect_exact_ports, linked_ports, sync_node_ports_from_live_ifaces
from real_network import RealNetworkManager


class MonitoringLogicTests(unittest.TestCase):
    def setUp(self):
        self.store = mock.Mock()
        self.store.seed.side_effect = lambda _key, init: init()
        self.notifier = mock.Mock()
        self.real = RealNetworkManager(self.store, self.notifier)
        self.addCleanup(self.real.close)

    def add_node(self, suffix, **access):
        self.real.add_node({
            'name': f'device-{suffix}',
            'realAccess': {'host': f'192.0.2.{suffix}', **access},
        })

    def test_automatic_poll_only_collects_enabled_devices(self):
        self.add_node(1, pollEnabled=True)
        self.add_node(2, pollEnabled=False)
        with mock.patch.object(self.real, '_probe_device', return_value={'online': True, 'ports': {}}) as probe:
            self.real.poll_now(automatic=True)
            self.assertEqual([call.args[0]['id'] for call in probe.call_args_list], [1])
            self.real.poll_now(2)
            self.assertEqual(probe.call_args.args[0]['id'], 2)

    def test_monitor_projection_is_consistent(self):
        self.add_node(1, protocol='mikrotik-api', port=8728,
                      username='reader', password='example', snmpCommunity='example')
        initial = self.real.snapshot(monitoring=True)['nodes'][0]['realAccess']
        self.assertEqual(initial, {
            'host': '192.0.2.1', 'protocol': 'mikrotik-api', 'port': 8728,
            'useHttps': False, 'pollEnabled': True,
        })
        with mock.patch.object(self.real, '_probe_device', return_value={'online': True, 'ports': {}}):
            current = self.real.poll_now(1, monitoring=True)['nodes'][0]['realAccess']
        self.assertEqual(current, initial)
        self.assertNotIn('realAccess', self.real.snapshot(strip_access=True)['nodes'][0])

    def test_diagnostic_ssh_uses_fixed_command_and_binary_uses_fixed_path(self):
        self.add_node(1, protocol='mikrotik-ssh')
        self.add_node(2, protocol='mikrotik-api')
        self.add_node(3, protocol='mikrotik-rest')
        with (mock.patch.object(self.real, '_mikrotik_ssh', return_value='ok') as ssh,
              mock.patch.object(self.real, '_ros_api_exec', return_value=[[]]) as api,
              mock.patch.object(self.real, '_mikrotik_rest', return_value=[]) as rest):
            self.assertEqual(self.real.run_cli(1, '/ip/address/print', read_only=True), 'ok')
            self.assertEqual(ssh.call_args.args[1], '/ip address print without-paging')
            self.real.run_cli(2, '/ip/address/print', read_only=True)
            self.assertEqual(api.call_args.args[1], [['/ip/address/print']])
            self.real.run_cli(3, '/ip/address/print', read_only=True)
            self.assertEqual(rest.call_args.args[1], 'ip/address')
            for slot in (1, 2, 3):
                with self.assertRaises(AuthError):
                    self.real.run_cli(slot, '/ip/address/print extra', read_only=True)
            self.assertEqual((ssh.call_count, api.call_count, rest.call_count), (1, 1, 1))

    def test_parallel_links_and_interface_ids_survive_refresh(self):
        a = {'id': 1, 'name': 'A', 'ports': [1, 2], 'portNames': {'1': 'ether1', '2': 'ether2'}}
        b = {'id': 2, 'name': 'B', 'ports': [1, 2], 'portNames': {'1': 'ether1', '2': 'ether2'}}
        graph = {'nodes': [a, b], 'links': []}
        connect_exact_ports(graph, a, b, 'ether1', 'ether1')
        connect_exact_ports(graph, a, b, 'ether2', 'ether2')
        expected = deepcopy(graph['links'])
        connect_exact_ports(graph, b, a, 'ether2', 'ether2')
        sync_node_ports_from_live_ifaces(a, {'ether2': {}, 'ether10': {}}, linked_ports(graph, 1))
        self.assertEqual(len(expected), 2)
        self.assertEqual(graph['links'], expected)
        self.assertEqual(a['portNames'], {'1': 'ether1', '2': 'ether2', '3': 'ether10'})

    def test_verified_import_keeps_actual_port_identity_and_access(self):
        self.add_node(1, protocol='tcp-ping', pollEnabled=False)
        with mock.patch('real_network.time.monotonic', return_value=100.0):
            self.real._scan_access = {'match': (160.0, {
                'host': '192.0.2.1', 'protocol': 'mikrotik-api', 'port': 8729,
                'useHttps': True, 'username': 'device-reader', 'password': 'example',
            })}
            item = {
                'name': 'device-1', 'ip': '192.0.2.1', 'existingId': 1, 'verificationId': 'match',
                'portNames': {'1': 'ether2', '2': 'ether1'}, 'model': 'RB5009UG+S+',
                'detectedModel': 'RB5009UG+S+',
            }
            with mock.patch.object(self.real, 'poll_now'):
                self.real.apply_discovered([item])
        node = self.real.get_graph()['nodes'][0]
        self.assertEqual(node['portNames'], {'1': 'ether1', '2': 'ether2'})
        access = node['realAccess']
        self.assertEqual((access['port'], access['useHttps'], access['pollEnabled']), (8729, True, False))
        self.assertEqual((access['username'], access['password']), ('device-reader', 'example'))

    def test_counter_wrap_and_missing_status(self):
        old = {'eth0': {'rxBytes': (1 << 32) - 10, 'rxCounterBits': 32}}
        new = {'eth0': {'rxBytes': 5, 'rxCounterBits': 32}}
        with mock.patch('real_network.time.monotonic', side_effect=[100.0, 101.0]):
            self.real._apply_rate_deltas(1, old)
            self.real._apply_rate_deltas(1, new)
        self.assertEqual(new['eth0']['rxBps'], 120)
        self.add_node(1)
        with self.real.lock:
            self.real.graph['nodes'][0]['realAlerts'] = {'watchAllUpPorts': True}
            self.real.live[1] = {'online': True, 'ports': {'eth0': {'up': True}}}
        with mock.patch.object(self.real, '_probe_device', return_value={'online': True, 'ports': {'eth0': {'up': None}}}):
            self.real.poll_now(1)
        self.notifier.emit.assert_not_called()
