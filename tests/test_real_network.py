import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from auth_notify import NotificationManager
from lab_store import LabStore
from real_network import RealNetworkManager, _ber_oid, _decode_oid, _snmp_packet


class RealNetworkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = LabStore(Path(self.tmp.name))
        self.notifier = NotificationManager(self.store)
        self.real = RealNetworkManager(self.store, notifier=self.notifier)

    def tearDown(self):
        self.real.close()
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


if __name__ == '__main__':
    unittest.main()
