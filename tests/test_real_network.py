import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from auth_notify import AuthManager, NotificationManager
from http_handler import Handler
from lab_store import LabStore
from mcp_server import McpServer, tool_allowed
from real_discovery import extract_phys_port, match_device_model
from real_network import RealNetworkManager, _ber_oid, _decode_oid, _snmp_packet


class RealNetworkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = LabStore(Path(self.tmp.name))
        self.notifier = NotificationManager(self.store)
        self.real = RealNetworkManager(self.store, notifier=self.notifier)

    def tearDown(self):
        self.real.close()
        self.notifier.close()
        self.tmp.cleanup()

    def test_snmp_ber_oid_roundtrip_and_packet(self):
        oid = '1.3.6.1.2.1.2.2.1.8.1'
        encoded = _ber_oid(oid)
        self.assertEqual(encoded[0], 0x06)
        self.assertEqual(_decode_oid(encoded[2:]), oid)
        pkt = _snmp_packet('public', 0xA0, 42, [oid])
        self.assertEqual(pkt[0], 0x30)
        self.assertIn(b'public', pkt)

    def test_real_crud_secret_masking_and_stripping(self):
        snap = self.real.add_node({
            'name': 'CORE-PROD-1',
            'kind': 'device',
            'model': 'eltex-mes5324',
            'realAccess': {
                'protocol': 'snmp-v2c',
                'host': '192.168.10.1',
                'port': 161,
                'snmpCommunity': 'secr3tComm',
                'pollEnabled': False,
            },
        })
        self.assertEqual(len(snap['nodes']), 1)
        acc = snap['nodes'][0]['realAccess']
        self.assertEqual(acc['host'], '192.168.10.1')
        self.assertEqual(acc['snmpCommunity'], '********')
        self.assertTrue(acc['hasCommunity'])

        # Editing non-secret fields preserves community
        snap2 = self.real.edit_node(1, {
            'realAccess': {
                'protocol': 'snmp-v2c',
                'host': '192.168.10.2',
                'port': 161,
                'snmpCommunity': '********',
            },
        })
        self.assertEqual(self.real.graph['nodes'][0]['realAccess']['snmpCommunity'], 'secr3tComm')
        self.assertEqual(snap2['nodes'][0]['realAccess']['host'], '192.168.10.2')

        # Viewer/guest snapshot strips access completely
        stripped = self.real.snapshot(strip_access=True)
        self.assertNotIn('realAccess', stripped['nodes'][0])

    def test_mikrotik_native_api_probe(self):
        self.real.add_node({
            'name': 'GW-REAL',
            'kind': 'router',
            'model': 'CCR2004-16G-2S+',
            'realAccess': {
                'protocol': 'mikrotik-api',
                'host': '10.0.0.1',
                'port': 8728,
                'username': 'monitor',
                'password': 'pw',
                'pollEnabled': False,
            },
        })
        fake_res = [
            [{'cpu-load': '7', 'uptime': '5d12h', 'version': '7.16.2'}],
            [{'name': 'ether1', 'running': 'true', 'disabled': 'false', 'rx-byte': '1000', 'tx-byte': '2000'}],
        ]
        with mock.patch.object(self.real, '_ping_rtt', return_value=(True, 2.3)), \
             mock.patch.object(self.real, '_ros_api_exec', return_value=fake_res):
            snap = self.real.poll_now(1)
        mon = snap['nodes'][0]['liveMonitor']
        self.assertTrue(mon['online'])
        self.assertEqual(mon['cpuLoad'], 7)
        self.assertEqual(mon['version'], '7.16.2')
        self.assertTrue(mon['ports']['ether1']['up'])
        self.assertEqual(snap['nodes'][0]['status'], 'running')

    def test_rate_delta_cli_and_add_neighbor(self):
        self.real.add_node({
            'name': 'CORE-REAL',
            'kind': 'router',
            'model': 'RB5009UG+S+',
            'realAccess': {
                'protocol': 'mikrotik-api',
                'host': '10.10.10.1',
                'port': 8728,
                'username': 'admin',
                'password': 'pw',
                'pollEnabled': False,
            },
        })
        ports1 = {'ether1': {'up': True, 'rxBytes': 1000, 'txBytes': 2000}}
        ports2 = {'ether1': {'up': True, 'rxBytes': 3000, 'txBytes': 6000}}
        with mock.patch('real_network.time.monotonic', side_effect=[100.0, 102.0]):
            self.real._apply_rate_deltas(1, ports1)
            self.real._apply_rate_deltas(1, ports2)
        self.assertGreater(ports2['ether1']['rxBps'], 7000)
        self.assertGreater(ports2['ether1']['txBps'], 14000)

        with mock.patch.object(self.real, '_ros_api_exec', return_value=[[{'address': '10.10.10.1/24'}]]):
            out = self.real.run_cli(1, '/ip/address/print')
            self.assertIn('10.10.10.1/24', out)

        with mock.patch.object(self.real, 'poll_now', side_effect=lambda *a, **k: self.real.snapshot()):
            snap_nb = self.real.add_neighbor_node(1, {
                'identity': 'SW-ACCESS-1',
                'address': '10.10.10.2',
                'interface': 'ether2',
                'interfaceName': 'sfp-sfpplus1',
                'board': 'CRS326-24G-2S+',
            })
        self.assertEqual(len(snap_nb['nodes']), 2)
        self.assertEqual(len(snap_nb['links']), 1)
        self.assertEqual(snap_nb['nodes'][1]['realAccess']['host'], '10.10.10.2')

    def test_exact_port_parsing_models_and_shared_l2_port_hub(self):
        self.assertEqual(extract_phys_port('ether3,bridge'), 'ether3')
        self.assertEqual(extract_phys_port('bridge1/ether1'), 'ether1')
        self.assertEqual(extract_phys_port('vlan20,sfp-sfpplus1,br-core'), 'sfp-sfpplus1')

        _, mid_lhg, ports_lhg, _, _, _ = match_device_model(board='RBLHGGR', platform='MikroTik')
        self.assertEqual(mid_lhg, 'RBLHGGR')
        self.assertEqual(len(ports_lhg), 1)

        _, mid_u6, ports_u6, _, _, _ = match_device_model(platform='U6-Pro,', remote_if='eth0')
        self.assertEqual(mid_u6, 'unifi-u6-pro')
        self.assertEqual(len(ports_u6), 1)

        self.real.add_node({
            'name': 'RB5009-1',
            'kind': 'router',
            'model': 'RB5009UG+S+',
            'realAccess': {'protocol': 'tcp-ping', 'host': '192.168.254.2', 'pollEnabled': False},
        })
        with mock.patch.object(self.real, 'poll_now', side_effect=lambda *a, **k: self.real.snapshot()), \
             mock.patch('real_network.snmp_v2_get', return_value={}):
            self.real.add_neighbor_node(1, {
                'identity': 'MikroTik_lte',
                'address': '192.168.254.1',
                'interface': 'ether3,bridge',
                'interfaceName': 'ether1',
                'board': 'RBLHGGR',
                'platform': 'MikroTik',
            })
            snap = self.real.add_neighbor_node(1, {
                'identity': 'Dom25',
                'address': '192.168.254.110',
                'interface': 'ether3,bridge',
                'interfaceName': 'eth0',
                'platform': 'U6-Pro,',
            })
        rb5009_links = [l for l in snap['links'] if l['a'][0] == 1 or l['b'][0] == 1]
        self.assertEqual(len(rb5009_links), 1)
        ep = rb5009_links[0]['a'] if rb5009_links[0]['a'][0] == 1 else rb5009_links[0]['b']
        # Port 3 (ether3) must be used on RB5009-1 — NOT port 1 (ether1)!
        self.assertEqual(ep[1], 3)
        lte_node = next(n for n in snap['nodes'] if n['name'] == 'MikroTik_lte')
        self.assertEqual(len(lte_node['ports']), 1)

    def test_unifi_snmp_wifi_telemetry_and_deep_inspect(self):
        self.real.add_node({
            'name': 'Dom25',
            'kind': 'device',
            'model': 'unifi-u6-pro',
            'realAccess': {'protocol': 'snmp-v2c', 'host': '192.168.254.110', 'port': 161, 'snmpCommunity': 'public', 'pollEnabled': False},
        })
        fake_get = {
            '1.3.6.1.2.1.1.5.0': 'Dom25',
            '1.3.6.1.2.1.1.3.0': 9690900,
            '1.3.6.1.2.1.1.1.0': 'U6-Pro 8.8.16.20189',
            '1.3.6.1.2.1.1.2.0': '1.3.6.1.4.1.41112',
        }

        def fake_walk(_h, _p, _c, base_oid, **_kw):
            if base_oid == '1.3.6.1.2.1.1':
                return {'1.0': 'U6-Pro 8.8.16.20189', '2.0': '1.3.6.1.4.1.41112', '5.0': 'Dom25'}
            if base_oid == '1.3.6.1.2.1.2.2.1.2':
                return {'2': 'eth0', '23': 'eth0.100'}
            if base_oid == '1.3.6.1.2.1.2.2.1.8':
                return {'2': 1, '23': 1}
            if base_oid == '1.3.6.1.4.1.41112.1.6.1':
                return {
                    '1.1.2.1': 'wifi0', '1.1.3.1': 'ng', '1.1.6.1': 22, '1.1.9.1': 5,
                    '1.1.2.2': 'wifi1', '1.1.3.2': 'na', '1.1.6.2': 13, '1.1.9.2': 3,
                    '2.1.4.1': 11, '2.1.4.4': 36, '2.1.6.1': 'Dom25', '2.1.6.2': 'element-mesh',
                }
            return {}

        with mock.patch.object(self.real, '_ping_rtt', return_value=(True, 0.8)), \
             mock.patch('real_network.snmp_v2_get', return_value=fake_get), \
             mock.patch('real_network.snmp_v2_walk', side_effect=fake_walk):
            info = self.real.inspect_snmp_deep(slot=1)
        self.assertTrue(info['online'])
        self.assertEqual(info['vendor'], 'Ubiquiti UniFi')
        self.assertEqual(info['inferredRole'], 'ap')
        self.assertEqual(info['recommendedModel'], 'unifi-u6-pro')
        self.assertEqual(info['vlans'], [100])
        self.assertEqual(info['wifi']['clients'], 8)
        self.assertEqual(info['wifi']['ssids'], ['Dom25'])

    def test_camera_nas_ups_server_fingerprinting(self):
        _, mid_cam, ports_cam, _, role_cam, _ = match_device_model(open_ports=[554, 80], mac='C0:56:E3:11:22:33')
        self.assertEqual(mid_cam, 'infra-ipcam-poe')
        self.assertEqual(role_cam, 'camera')
        self.assertEqual(len(ports_cam), 1)

        _, mid_nas, ports_nas, pnames_nas, role_nas, _ = match_device_model(open_ports=[5000, 445], mac='00:11:32:AA:BB:CC')
        self.assertIsNone(mid_nas)
        self.assertEqual(role_nas, 'storage')
        self.assertEqual(pnames_nas, {'1': 'eth0'})

        _, mid_ups, _, _, role_ups, _ = match_device_model(open_ports=[3493], sys_descr='APC Smart-UPS 3000')
        self.assertEqual(mid_ups, 'infra-ups-3000')
        self.assertEqual(role_ups, 'ups')

        _, mid_pve, ports_pve, pnames_pve, role_pve, _ = match_device_model(open_ports=[8006, 22])
        self.assertIsNone(mid_pve)
        self.assertEqual(role_pve, 'server')
        self.assertEqual(pnames_pve, {'1': 'eth0'})

    def test_per_device_port_and_cpu_alerts(self):
        self.real.add_node({
            'name': 'CORE-ALERT',
            'kind': 'router',
            'model': 'RB5009UG+S+',
            'realAccess': {'protocol': 'mikrotik-api', 'host': '10.0.0.1', 'port': 8728, 'pollEnabled': False},
            'realAlerts': {
                'notifyDown': True,
                'notifyRecovery': True,
                'watchAllUpPorts': False,
                'watchPorts': ['ether2'],
                'cpuThreshold': 80,
                'tempThreshold': 70,
            },
        })
        self.real.live[1] = {
            'online': True, 'cpuLoad': 15, 'temperature': '45',
            'ports': {'ether2': {'up': True}, 'ether4': {'up': True}},
        }
        with mock.patch.object(self.real, '_probe_device', return_value={
            'online': True, 'cpuLoad': 92, 'temperature': '48',
            'ports': {'ether2': {'up': False}, 'ether4': {'up': False}},
        }), mock.patch.object(self.notifier, 'emit') as m_emit:
            self.real.poll_now(1)
        titles = [c.args[1] for c in m_emit.call_args_list]
        self.assertTrue(any('ether2' in t for t in titles))
        self.assertFalse(any('ether4' in t for t in titles))
        self.assertTrue(any('CPU' in t for t in titles))

    def test_monitor_role_rbac_boundaries(self):
        auth = AuthManager(self.store)
        auth.setup_initial_admin('admin1', 'AdminPass123')
        mon = auth.create_user({'username': 'noc_mon', 'password': 'MonitorPass123', 'role': 'monitor'})
        self.assertEqual(mon['role'], 'monitor')
        self.assertTrue(auth.has_min_role(mon, Handler._required_role('/api/real/poll', 'POST')))
        self.assertTrue(auth.has_min_role(mon, Handler._required_role('/api/real/snmp-inspect', 'POST')))
        self.assertTrue(auth.has_min_role(mon, Handler._required_role('/api/real/cli', 'POST')))
        self.assertFalse(auth.has_min_role(mon, Handler._required_role('/api/lab/start', 'POST')))
        self.assertFalse(auth.has_min_role(mon, Handler._required_role('/api/credentials', 'GET')))
        self.assertFalse(auth.has_min_role(mon, Handler._required_role('/api/nodes', 'POST')))

    def test_mcp_full_control_tools_and_sync_from_router(self):
        self.assertTrue(tool_allowed('lab_manage_node', 'admin'))
        self.assertTrue(tool_allowed('lab_sync_from_router', 'engineer'))
        self.assertFalse(tool_allowed('lab_manage_node', 'viewer'))
        self.assertFalse(tool_allowed('lab_manage_node', 'monitor'))
        self.assertFalse(tool_allowed('real_manage_topology', 'monitor'))

        class FakeLab:
            def __init__(self, store, real, state_dir):
                self.store = store
                self.real = real
                self.state = Path(state_dir)
                from threading import RLock
                self.lock = RLock()
                self.graph = {
                    'nodes': [
                        {'id': 1, 'name': 'CORE1', 'kind': 'router', 'ports': [1, 2], 'portNames': {'1': 'ether1', '2': 'ether2'}},
                        {'id': 2, 'name': 'CORE2', 'kind': 'router', 'ports': [1, 2], 'portNames': {'1': 'ether1', '2': 'ether2'},
                         'script': '/interface vlan add interface=br-core name=vlan100-PROD vlan-id=100 comment="Users"\n/ip address add address=10.100.0.1/24 interface=vlan100-PROD\n'},
                    ],
                    'links': [],
                    'groups': [],
                    'notes': [],
                }

            def snapshot(self, include_scripts=True):
                return {**self.graph, 'nodes': [{**n, 'status': 'running' if n['id'] == 1 else 'stopped'} for n in self.graph['nodes']]}

            def lookup(self, slot):
                return next(n for n in self.graph['nodes'] if n['id'] == slot)

            def credentials(self, slot):
                return {'username': 'admin', 'password': 'pw'}

            def edit_node(self, slot, data):
                for n in self.graph['nodes']:
                    if n['id'] == slot:
                        n.update(data)

        flab = FakeLab(self.store, self.real, self.tmp.name)
        mcp = McpServer(flab)

        with mock.patch.object(mcp, '_rest_call', side_effect=[
            [{'vlan-id': 10, 'name': 'vlan10-MGMT', 'comment': 'Prod MGMT'}, {'vlan-id': 20, 'name': 'vlan20-SRV'}],
            [{'interface': 'vlan10-MGMT', 'address': '10.10.10.1/24'}],
        ]):
            res = mcp._call_tool('lab_sync_from_router', {})
        self.assertFalse(res.get('isError'))
        vlans1 = flab.graph['nodes'][0]['vlans']
        self.assertEqual([v['id'] for v in vlans1], [10, 20])
        self.assertEqual(vlans1[0]['subnet'], '10.10.10.1/24')
        # Stopped CORE2 synced from .rsc script!
        vlans2 = flab.graph['nodes'][1]['vlans']
        self.assertEqual(vlans2, [{'id': 100, 'name': 'vlan100-PROD', 'comment': 'Users', 'subnet': '10.100.0.1/24'}])

        # REST failure falls back to SSH /export (including line continuations & DHCP network)
        with mock.patch.object(mcp, '_rest_call', side_effect=RuntimeError('REST down')), \
             mock.patch.object(mcp, '_ssh_exec', side_effect=[
                 '/interface vlan\nadd interface=br-core name=vlan30-DMZ \\\n    vlan-id=30 comment="DMZ"',
                 '/ip address\nadd address=10.30.0.1/24 interface=vlan30-DMZ',
                 '/ip dhcp-server network\nadd address=10.30.0.0/24 gateway=10.30.0.1',
             ]):
            res_ssh = mcp._call_tool('lab_sync_from_router', {'router': 'CORE1', 'replace_vlans': True})
        self.assertFalse(res_ssh.get('isError'))
        self.assertEqual(flab.graph['nodes'][0]['vlans'], [{'id': 30, 'name': 'vlan30-DMZ', 'comment': 'DMZ', 'subnet': '10.30.0.0/24'}])

        res_real = mcp._call_tool('real_manage_topology', {
            'action': 'add_node',
            'data': {'name': 'SW-PROD', 'kind': 'device', 'realAccess': {'protocol': 'snmp-v2c', 'host': '10.0.0.5'}},
        })
        self.assertFalse(res_real.get('isError'))
        self.assertEqual(len(self.real.get_graph()['nodes']), 1)


if __name__ == '__main__':
    unittest.main()
