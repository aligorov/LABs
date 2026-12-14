import asyncio
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from design_catalog import DESIGN_MODELS
from design_engine import (
    build_design_bom,
    generate_node_cli,
    run_design_audit,
)
from fabric import Fabric
from lab import PORT_NAME_RE, archive_graph
from models_catalog import MIKROTIK_MODELS, VENDOR_MODELS


class _DummyStream:
    def __init__(self):
        self.sent = []

    class _T:
        def get_write_buffer_size(self):
            return 0

    transport = _T()

    def writelines(self, parts):
        self.sent.append(b''.join(parts))


class DesignCatalogAndEngineTests(unittest.TestCase):
    def test_catalog_models_and_port_names(self):
        for key in (
            'eltex-mes2324p', 'eltex-mes5324', 'eltex-esr100',
            'unifi-udm-pro', 'unifi-usw-pro-24-poe', 'unifi-u7-pro',
            'tplink-sg3428xmp', 'tplink-sx3008f', 'tplink-eap670',
            'infra-patch-24', 'infra-ups-3000', 'infra-server-1u',
        ):
            self.assertIn(key, DESIGN_MODELS)
            m = DESIGN_MODELS[key]
            self.assertGreater(len(m['portNames']), 0)
            for pname in m['portNames'].values():
                self.assertRegex(pname, PORT_NAME_RE)
        self.assertIn('eltex-vesr', VENDOR_MODELS)
        for mid, mdata in MIKROTIK_MODELS.items():
            self.assertIn('hardware', mdata, f'{mid} missing hardware metadata')

    def test_archive_graph_roundtrip_with_design_fields(self):
        raw = {
            'uiMode': 'design',
            'groups': [{'id': 'rack-1', 'name': 'Шкаф 1', 'x': 100, 'y': 100, 'rackUnits': 42, 'kind': 'rack'}],
            'nodes': [
                {
                    'id': 1, 'name': 'SW1', 'kind': 'device', 'model': 'eltex-mes2324p',
                    'ports': list(range(1, 29)), 'x': 100, 'y': 100, 'groupId': 'rack-1', 'rackUnit': 40,
                    'mgmtIp': '10.99.0.10/24', 'mgmtVlan': 99,
                    'portPlan': {'1': {'mode': 'access', 'pvid': 10, 'vlans': [], 'lag': '', 'desc': 'PC'}},
                },
                {
                    'id': 2, 'name': 'AP1', 'kind': 'device', 'model': 'unifi-u7-pro',
                    'ports': [1], 'x': 300, 'y': 100,
                },
            ],
            'links': [
                {
                    'id': 'L1', 'a': [1, 1], 'b': [2, 1],
                    'media': 'copper', 'speedMbps': 1000, 'lengthM': 15.0,
                    'label': 'CAB-01', 'vlans': '10,20', 'lag': 'Po1',
                },
            ],
            'next_id': 3,
        }
        parsed = archive_graph(raw)
        self.assertEqual(parsed['uiMode'], 'design')
        self.assertEqual(parsed['groups'][0]['rackUnits'], 42)
        self.assertEqual(parsed['nodes'][0]['rackUnit'], 40)
        self.assertEqual(parsed['nodes'][0]['mgmtIp'], '10.99.0.10/24')
        self.assertEqual(parsed['links'][0]['label'], 'CAB-01')
        self.assertEqual(parsed['links'][0]['speedMbps'], 1000)

    def test_drc_audit_catches_poe_speed_rack_and_vlan_issues(self):
        graph = {
            'groups': [{'id': 'g1', 'name': 'Шкаф А', 'x': 0, 'y': 0, 'rackUnits': 42}],
            'nodes': [
                {
                    'id': 1, 'name': 'MES-AGG', 'kind': 'device', 'model': 'eltex-mes5324',
                    'ports': list(range(1, 27)), 'groupId': 'g1', 'rackUnit': 40,
                    'portPlan': {'1': {'mode': 'trunk', 'pvid': 1, 'vlans': [10, 20]}},
                },
                {
                    'id': 2, 'name': 'AP-WIFI7', 'kind': 'device', 'model': 'unifi-u7-pro',
                    'ports': [1], 'groupId': 'g1',
                    'portPlan': {'1': {'mode': 'trunk', 'pvid': 1, 'vlans': [10, 30]}},
                },
                {
                    'id': 3, 'name': 'SRV-1', 'kind': 'device', 'model': 'infra-server-1u',
                    'ports': [1, 2, 3, 4, 5], 'groupId': 'g1', 'rackUnit': 40,
                },
            ],
            'links': [
                {'id': 'L1', 'a': [1, 1], 'b': [2, 1], 'media': 'copper'},
            ],
        }
        rep = run_design_audit(graph)
        codes = {f['code'] for f in rep['findings']}
        self.assertIn('NO_POE_ON_PORT', codes)
        self.assertIn('PORT_TRANSCEIVER_NEEDED', codes)
        self.assertIn('SPEED_BOTTLENECK', codes)
        self.assertIn('VLAN_LINK_MISMATCH', codes)
        self.assertIn('RACK_UNIT_COLLISION', codes)

    def test_bom_and_vendor_cli_generators(self):
        graph = {
            'groups': [{'id': 'g1', 'name': 'Шкаф 1', 'x': 0, 'y': 0}],
            'nodes': [
                {'id': 1, 'name': 'ELTEX-SW1', 'kind': 'device', 'model': 'eltex-mes2324p',
                 'ports': list(range(1, 29)), 'groupId': 'g1', 'mgmtIp': '10.99.0.11/24', 'mgmtVlan': 99,
                 'portPlan': {'1': {'mode': 'access', 'pvid': 10}, '25': {'mode': 'trunk', 'pvid': 1, 'vlans': [10, 99]}}},
                {'id': 2, 'name': 'TPL-SW1', 'kind': 'device', 'model': 'tplink-sg3428x',
                 'ports': list(range(1, 29)), 'groupId': 'g1',
                 'portPlan': {'25': {'mode': 'trunk', 'pvid': 1, 'vlans': [10, 99]}}},
                {'id': 3, 'name': 'U7-1', 'kind': 'device', 'model': 'unifi-u7-pro', 'ports': [1]},
            ],
            'links': [
                {'id': 'L1', 'a': [1, 25], 'b': [2, 25], 'media': 'dac', 'lengthM': 1.0, 'vlans': '10,99'},
                {'id': 'L2', 'a': [1, 1], 'b': [3, 1], 'media': 'copper', 'lengthM': 20.0},
            ],
        }
        bom = build_design_bom(graph)
        self.assertEqual(bom['totals']['devices'], 3)
        self.assertEqual(bom['totals']['links'], 2)
        self.assertIn('ELTEX-SW1', bom['cablesCsv'])
        self.assertTrue(any('DAC' in t['item'] for t in bom['transceiversAndCables']))

        eltex_cli = generate_node_cli(graph, 1)['config']
        self.assertIn('vlan database', eltex_cli)
        self.assertIn('interface gigabitethernet 1/0/1', eltex_cli)
        self.assertIn('switchport access vlan 10', eltex_cli)
        self.assertIn('interface tengigabitethernet 1/0/1', eltex_cli)

        tpl_cli = generate_node_cli(graph, 2)['config']
        self.assertIn('switchport general allowed vlan 10,99 tagged', tpl_cli)

    def test_catalog_cli_matches_platform_or_explicitly_declines(self):
        for kind, catalog in (('router', MIKROTIK_MODELS), ('qemu', VENDOR_MODELS), ('device', DESIGN_MODELS)):
            for key, model in catalog.items():
                with self.subTest(model=key):
                    hw = model['hardware']
                    graph = {'nodes': [{'id': 1, 'name': 'N1', 'kind': kind, 'model': key,
                                        'ports': list(range(1, model['ports'] + 1))}], 'links': []}
                    vendor = hw['vendor']
                    if (kind == 'qemu' or vendor == 'infra' or (vendor == 'tplink' and hw['role'] != 'switch')
                            or (vendor == 'eltex' and hw['role'] == 'ap')):
                        with self.assertRaisesRegex(ValueError, 'нет CLI-шаблона'):
                            generate_node_cli(graph, 1)
                    else:
                        result = generate_node_cli(graph, 1)
                        self.assertTrue(result['format'].startswith(vendor + '-'))
                        self.assertTrue(result['config'])

    def test_fabric_8021q_vlan_isolation_and_tagging(self):
        async def run():
            fab = Fabric()
            self.addCleanup(fab.close)
            # Switch slot 10 has 3 ports connected to (1,1)=access10, (2,1)=trunk10,20, (3,1)=access20
            links = [((10, 1), (1, 1)), ((10, 2), (2, 1)), ((10, 3), (3, 1))]
            switches = {10: [1, 2, 3]}
            plans = {
                (10, 1): {'mode': 'access', 'pvid': 10, 'vlans': []},
                (10, 2): {'mode': 'trunk', 'pvid': 1, 'vlans': [10, 20]},
                (10, 3): {'mode': 'access', 'pvid': 20, 'vlans': []},
            }
            await fab.patch(links, switches, {}, switch_port_plans=plans)
            s1, s2, s3 = _DummyStream(), _DummyStream(), _DummyStream()
            fab.streams = {(1, 1): s1, (2, 1): s2, (3, 1): s3}
            frame = b'\xff\xff\xff\xff\xff\xff\x52\x54\x00\x00\x01\x01\x08\x00' + b'\xaa' * 46
            fab.forward((1, 1), len(frame).to_bytes(4, 'big'), frame)
            # Trunk port (2,1) receives tagged frame (0x8100 + vid 10)
            self.assertEqual(len(s2.sent), 1)
            self.assertEqual(s2.sent[0][4 + 12:4 + 16], b'\x81\x00\x00\x0a')
            # Access VLAN 20 port (3,1) MUST NOT receive VLAN 10 frame
            self.assertEqual(len(s3.sent), 0)

        asyncio.run(run())


if __name__ == '__main__':
    unittest.main()
