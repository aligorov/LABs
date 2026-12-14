"""Ethernet regressions using only in-process virtual peers."""
import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fabric import Fabric
from gateway_bridge import GatewayBridge
from lab import Lab, RequestError
from test_design_mode import _DummyStream

RAW = b'\xff' * 6 + b'\x52\x54\x00\x00\x01\x01\x08\x00' + b'\xaa' * 46
TAGGED = RAW[:12] + b'\x81\x00\x00\x0a' + RAW[12:]
ACCESS = {'mode': 'access', 'pvid': 10}
TRUNK = {'mode': 'trunk', 'pvid': 1, 'vlans': [10, 20]}


class FabricTest(unittest.TestCase):
    def setUp(self):
        self.f = Fabric()
        self.addCleanup(self.f.close)
        self.links = [((10, p), (p, 1)) for p in (1, 2, 3)]
        self.switches = {10: [1, 2, 3]}
        self.plans = {(10, 1): ACCESS, (10, 2): TRUNK, (10, 3): {'mode': 'access', 'pvid': 20}}
        self.f.streams = {(n, 1): _DummyStream() for n in range(1, 5)}

    def configure(self, **impairment):
        meta = {str(i): {'a': a, 'b': b} for i, (a, b) in enumerate(self.links, 1)}
        meta['2'].update(impairment)
        self.f.call(self.f.patch(self.links, self.switches, {}, link_meta=meta, switch_port_plans=self.plans))
        for lid, m in meta.items():
            self.f.call(self.f.capture_control(lid, [m['a'], m['b']], 'start'))

    def forward(self, n=1, frame=RAW):
        async def send():
            self.f.forward((n, 1), len(frame).to_bytes(4, 'big'), frame)
        self.f.call(send())

    def packets(self, n):
        return [frame[4:] for frame in self.f.streams[(n, 1)].sent]

    def test_per_cable_pcap_stats_and_loss(self):
        self.configure()
        self.forward()
        self.assertEqual(self.packets(2), [TAGGED])
        self.assertFalse(self.packets(3))
        self.assertEqual(self.f.call(self.f.export_pcap('2'))[40:], TAGGED)
        self.assertEqual(len(self.f.call(self.f.export_pcap('3'))), 24)
        self.assertEqual(self.f.stats['1']['bytes'], len(RAW))
        self.assertEqual(self.f.stats['2']['bytes'], len(TAGGED))
        self.configure(lossPct=100)
        self.forward()
        self.assertEqual(self.f.stats['2']['dropped'], 1)
        self.assertEqual(self.f.stats['1']['pkts'], 2)
        self.assertEqual(self.packets(2), [TAGGED])
        self.assertEqual(len(self.f.captures['2']['frames']), 1)
        self.f.call(self.f.patch([], {}, {}))
        self.assertFalse(self.f.stats or self.f.captures)

    def test_no_delayed_delivery_after_cable_replacement(self):
        self.configure(delayMs=30)
        self.forward()
        self.assertTrue(self.f.pending)
        self.links[1] = ((10, 2), (4, 1))
        self.configure()
        self.f.call(asyncio.sleep(0.05))
        self.assertFalse(self.packets(2) or self.packets(4))
        self.assertFalse(self.f.captures['2']['frames'])
        self.forward()
        self.assertEqual(self.packets(4), [TAGGED])
        self.assertEqual(self.f.stats['2']['pkts'], 1)

    def test_delayed_frame_survives_unrelated_edit(self):
        self.configure(delayMs=30)
        self.forward()
        self.links.pop()
        self.configure(delayMs=30)
        self.f.call(asyncio.sleep(0.06))
        self.assertEqual(self.packets(2), [TAGGED])
        self.assertFalse(self.f.pending)

    def test_many_passive_pairs_do_not_exhaust_python_stack(self):
        links, routes = [], {}
        last = (1, 1)
        for pair in range(600):
            # 50 x 24-port panels, chained via a different panel each time.
            panel = 10 + pair % 50
            first = (panel, 1 + pair // 50 * 2)
            second = (panel, first[1] + 1)
            links.append((last, first))
            routes[first], routes[second] = second, first
            last = second
        links.append((last, (2, 1)))
        self.f.call(self.f.patch(links, {}, {}, routes=routes))
        self.forward()
        self.assertEqual(self.packets(2), [RAW])

    def test_vlan_tag_in_both_directions_small_and_large_domain(self):
        for count in (2, 3):
            with self.subTest(endpoints=count):
                self.links = [((10, p), (p, 1)) for p in range(1, count + 1)]
                self.configure()
                self.f.streams[(1, 1)].sent.clear()
                self.f.streams[(2, 1)].sent.clear()
                self.forward(2, TAGGED)
                self.forward(2, TAGGED[:14])
                self.forward(2, TAGGED)
                self.assertEqual(self.packets(1), [RAW, RAW])
                self.forward(1)
                self.assertEqual(self.packets(2), [TAGGED])
                self.assertFalse(self.packets(3))

    def test_inter_switch_vlans_and_mac_learning(self):
        self.links = [((1, 1), (10, 1)), ((10, 2), (11, 1)), ((11, 2), (2, 1)), ((10, 3), (3, 1))]
        self.switches[11] = [1, 2]
        self.plans.update({(11, 1): TRUNK, (11, 2): ACCESS, (10, 3): ACCESS})
        self.configure()
        self.forward()
        self.assertEqual(self.packets(2), [RAW])
        self.assertEqual(self.f.captures['2']['frames'][0][1], TAGGED)
        self.forward(2, RAW[6:12] + b'\x52\x54\x00\x00\x02\x01' + RAW[12:])
        self.assertEqual(len(self.packets(1)), 1)
        self.assertEqual(len(self.packets(3)), 1)  # unicast learned in VLAN 10
        self.plans[(11, 1)] = {**TRUNK, 'vlans': [20]}
        self.configure()
        self.forward()
        self.assertEqual(len(self.packets(2)), 1)
        self.assertEqual(len(self.packets(3)), 2)

    def test_cycle_cannot_flood_indefinitely(self):
        self.links = [((1, 1), (10, 1)), ((10, 2), (11, 1)), ((10, 3), (11, 2)), ((11, 3), (2, 1))]
        self.switches[11] = [1, 2, 3]
        self.plans.clear()
        self.configure()
        self.forward()
        self.assertEqual(self.packets(2), [RAW])
        self.assertFalse(self.packets(1))
        self.assertTrue(all(st['pkts'] == 1 for st in self.f.stats.values()))

    def test_rates_at_high_load(self):
        async def check():
            with patch('fabric.time.monotonic', return_value=10.0) as clock:
                for count in (0, 512, 1000, 10000):
                    for _ in range(count):
                        self.f._record_link_traffic(str(count), 1500)
                    sample = (await self.f.link_stats_status()).get(str(count), {})
                    self.assertEqual(sample.get('bps', 0), count * 4000)
                    self.assertEqual(sample.get('pps', 0), round(count / 3, 1))
                clock.return_value = 13.2
                self.assertEqual((await self.f.link_stats_status())['10000']['bps'], 0)
        self.f.call(check())


class LabPatchTest(unittest.TestCase):
    def test_panel_path_status_is_consistent_without_mutating_the_project(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(GatewayBridge, '_find_binary', return_value=None):
            lab = Lab(Path(tmp), '127.0.0.1', None)
            try:
                for i in (1, 2):
                    lab.add_node(dict(kind='pc', name=f'PC{i}', x=0, y=0, ports=1))
                    lab.add_node(dict(kind='device', model='infra-patch-24', ports=2,
                                      name=f'Panel{i}', x=10, y=20, patchPairs=[[1, 2]]))
                for a, b in [([1, 1], [2, 1]), ([2, 2], [4, 1]), ([4, 2], [3, 1])]:
                    lab.update_link(dict(a=a, b=b))
                self.assertFalse(any(link['linkUp'] for link in lab.snapshot()['links']))
                with patch.object(lab, 'status', return_value='running'):
                    self.assertTrue(all(link['linkUp'] for link in lab.guest_graph()['links']))
                    self.assertTrue(all(c['link_up'] for c in lab.mcp._build_topology(False)['connections']))
                    self.assertFalse(any('linkUp' in link for link in lab.graph['links']))
                    lab.update_link_meta(lab.graph['links'][1]['id'], {'disabled': True}, include_state=True)
                    self.assertFalse(any(link['linkUp'] for link in lab.snapshot()['links']))
            finally:
                lab.close()

    def test_explicit_pairs_and_generic_switch(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(GatewayBridge, '_find_binary', return_value=None):
            lab = Lab(Path(tmp), '127.0.0.1', None)
            try:
                for i in range(1, 4):
                    lab.add_node(dict(kind='pc', name=f'PC{i}', x=0, y=0, ports=1))
                for model in ('infra-patch-24', 'infra-odf-24', None):
                    data = (dict(kind='device', model=model) if model else
                            dict(kind='switch', portPlan={'1': ACCESS, '2': ACCESS, '3': {'mode': 'access', 'pvid': 20}}))
                    lab.add_node(dict(name='S', x=20, y=20, ports=3, **data))
                    slot = lab.graph['nodes'][-1]['id']
                    for p in range(1, 4):
                        lab.update_link({'a': [p, 1], 'b': [slot, p]})
                    fab = lab.fabric
                    fab.streams = {(i, 1): _DummyStream() for i in range(1, 4)}
                    if model:
                        self.assertEqual(lab.guest_graph()['nodes'][-1]['status'], 'passive')
                        fab.forward((1, 1), b'', RAW)
                        self.assertFalse(fab.streams[(2, 1)].sent or fab.streams[(3, 1)].sent)
                        lab.edit_node(slot, {'patchPairs': [[1, 2]]})
                        with self.assertRaises(RequestError):
                            lab.edit_node(slot, {'patchPairs': [[1, 2], [1, 3]]})
                    fab.forward((1, 1), b'', RAW)
                    self.assertEqual(len(fab.streams[(2, 1)].sent), 1)
                    self.assertFalse(fab.streams[(3, 1)].sent)
                    lab.delete_nodes([slot])
            finally:
                lab.close()
