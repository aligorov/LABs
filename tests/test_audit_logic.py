from http.cookiejar import CookieJar
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock, Thread
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener

from auditor import _ping_ok, run_network_audit
from design_engine import build_design_bom, parse_vlan_spec, run_design_audit
from gateway_bridge import GatewayBridge
from http_handler import Handler
from lab import Lab
from mcp_server import McpServer


class AuditLogicTests(unittest.TestCase):
    def test_ping_summary_requires_at_least_one_reply(self):
        self.assertFalse(_ping_ok('4 packets transmitted, 0 received, 100% packet loss'))
        self.assertTrue(_ping_ok('4 packets transmitted, 1 received, 75% packet loss'))
        self.assertTrue(_ping_ok('1 packet transmitted, 1 packet received, 0% packet loss'))
        self.assertFalse(_ping_ok('ping: Network is unreachable'))

    def test_audit_preserves_partial_results(self):
        def rest(_slot, _user, _password, _method, path):
            if path == 'routing/bgp/session':
                raise RuntimeError('fixture timeout')
            if path == 'routing/ospf/neighbor':
                return [{'state': 'init', 'router-id': '192.0.2.1'}]
            return []

        lab = SimpleNamespace(
            graph={'nodes': [{'id': 1, 'name': 'R1'}], 'links': []},
            lock=RLock(), runs={}, status=lambda _: 'running',
            credentials=lambda _: {'username': 'fixture', 'password': 'fixture'},
            mcp=SimpleNamespace(_rest_call=rest),
        )
        report = run_network_audit(lab)
        self.assertEqual(report['summary']['status'], 'partial')
        self.assertEqual(report['summary']['routersChecked'], 0)
        self.assertEqual(report['routerIssues'][0]['sections']['bgp'], 'error')
        self.assertEqual(report['routingIssues'][0]['proto'], 'OSPF')

    def test_design_requires_matching_vlan_tags_and_port_speed(self):
        graph = {
            'nodes': [
                {'id': 1, 'name': 'S1', 'kind': 'switch', 'ports': [1],
                 'portPlan': {'1': {'mode': 'access', 'pvid': 10}}},
                {'id': 2, 'name': 'S2', 'kind': 'switch', 'ports': [1],
                 'portPlan': {'1': {'mode': 'trunk', 'vlans': [10]}}},
            ],
            'links': [{'id': 'L', 'a': [1, 1], 'b': [2, 1], 'speedMbps': 10000}],
        }
        codes = {f['code'] for f in run_design_audit(graph)['findings']}
        self.assertEqual(codes, {'VLAN_LINK_MISMATCH', 'LINK_SPEED_UNSUPPORTED'})
        cable = build_design_bom(graph)['cableSchedule'][0]
        self.assertEqual(cable['speedMbps'], 1000)
        self.assertEqual(cable['requestedSpeedMbps'], 10000)
        self.assertEqual(len(parse_vlan_spec('1-4094')), 4094)


class HttpAuditTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with patch.object(GatewayBridge, '_find_binary', return_value=None):
            self.lab = Lab(Path(tmp.name), '127.0.0.1', None)
        self.addCleanup(self.lab.close)
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        server.lab = self.lab
        self.addCleanup(server.server_close)
        t = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        t.start()
        self.addCleanup(t.join)
        self.addCleanup(server.shutdown)
        logger = patch.object(Handler, 'log_message')
        logger.start()
        self.addCleanup(logger.stop)
        self.base = f'http://127.0.0.1:{server.server_port}'
        self.client = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))
        self.csrf = None

    def api(self, path, method='GET', body=None, headers=None, *, include_csrf=True):
        req_headers = {'Content-Type': 'application/json', **(headers or {})}
        if include_csrf and self.csrf and method != 'GET':
            req_headers['X-CSRF-Token'] = self.csrf
        data = None if body is None else json.dumps(body).encode()
        req = Request(self.base + path, data=data, headers=req_headers, method=method)
        try:
            response = self.client.open(req, timeout=3)
        except HTTPError as exc:
            response = exc
        with response:
            return response.code, json.load(response)

    def setup_admin(self):
        code, res = self.api('/api/auth/setup', 'POST', {'username': 'admin', 'password': 'fixture-password'})
        self.assertEqual(code, 200)
        self.csrf = res['csrfToken']

    def login_monitor(self):
        self.lab.auth.create_user({'username': 'monitor', 'password': 'fixture-password', 'role': 'monitor'})
        code, res = self.api('/api/auth/login', 'POST', {'username': 'monitor', 'password': 'fixture-password'})
        self.assertEqual(code, 200)
        self.csrf = res['csrfToken']

    def test_initial_setup_and_gateway_status(self):
        self.assertEqual(self.api('/api/health'), (200, {'ok': True, 'setupRequired': True, 'gatewayReady': False}))
        self.setup_admin()
        self.assertFalse(self.api('/api/health')[1]['setupRequired'])
        self.assertTrue(self.api('/api/models')[1]['models'])
        self.assertIn('token', self.api('/api/mcp')[1])

    def test_personal_graph_rejects_shared_runtime_routes(self):
        self.setup_admin()
        self.login_monitor()
        payload = {'name': 'Fixture', 'kind': 'pc', 'ports': 1}
        personal = {'X-Workspace': 'personal'}
        with patch.object(self.lab, 'start') as start:
            self.assertEqual(self.api('/api/nodes', 'POST', payload, personal)[0], 200)
            self.assertEqual(self.api('/api/lab/start', 'POST', {}, personal)[0], 403)
            start.assert_not_called()
        self.assertEqual(self.lab.graph['nodes'], [])
        code, created = self.api('/api/groups', 'POST', {'name': 'Личная', 'nodeIds': [1]}, personal)
        self.assertEqual(code, 200)
        group = f"/api/groups/{created['group']['id']}"
        code, updated = self.api(group, 'PATCH', {'name': 'Переименована'}, personal)
        self.assertEqual(code, 200)
        self.assertEqual(updated['groups'][0]['name'], 'Переименована')
        code, removed = self.api(group, 'DELETE', {}, personal)
        self.assertEqual(code, 200)
        self.assertNotIn('groupId', removed['nodes'][0])
        self.assertEqual(self.lab.graph['groups'], [])

    def test_monitor_mcp_catalog_and_config_follow_role(self):
        self.setup_admin()
        self.login_monitor()
        self.assertNotIn('token', self.api('/api/mcp')[1])
        listing = {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}
        code, res = self.api('/mcp', 'POST', listing)
        self.assertEqual(code, 200)
        names = {tool['name'] for tool in res['result']['tools']}
        self.assertIn('real_routeros_cli', names)
        self.assertNotIn('lab_node_power', names)
        self.assertEqual(self.api('/mcp', 'POST', listing, include_csrf=False)[0], 403)
        self.lab.mcp.update_config(enabled=False)
        self.assertEqual(self.api('/mcp', 'POST', listing)[0], 503)

    def test_mcp_rotates_the_previously_visible_token_once(self):
        self.setup_admin()
        old = self.lab.mcp.get_config()
        old.pop('token_admin_only')
        self.lab.store.set('mcp', old)
        updated = McpServer(self.lab).get_config()
        self.assertNotEqual(updated['token'], old['token'])
        self.assertEqual(McpServer(self.lab).get_config()['token'], updated['token'])

    def test_monitor_http_projected_access_and_cli_context(self):
        self.setup_admin()
        self.login_monitor()
        self.lab.real.add_node({'name': 'Fixture', 'realAccess': {
            'host': '192.0.2.1', 'protocol': 'mikrotik-api', 'username': 'fixture', 'password': 'fixture',
            'pollEnabled': False,
        }})
        with patch.object(self.lab.real, '_probe_device', return_value={'online': True}), \
                patch.object(self.lab.real, 'run_cli', Mock(return_value='fixture')) as cli:
            code, graph = self.api('/api/lab?scope=real')
            self.assertEqual(code, 200)
            before = graph['nodes'][0]['realAccess']
            self.assertEqual(before['host'], '192.0.2.1')
            self.assertNotIn('username', before)
            self.assertNotIn('password', before)
            code, polled = self.api('/api/real/poll', 'POST', {'slot': 1})
            self.assertEqual(code, 200)
            self.assertEqual(polled['nodes'][0]['realAccess'], before)
            self.assertEqual(self.api('/api/real/cli', 'POST', {'slot': 1, 'command': '/interface/print'})[0], 200)
            cli.assert_called_once_with(1, '/interface/print', read_only=True)

    def test_shared_rack_api_creates_mounts_and_reports_inventory(self):
        self.setup_admin()
        group = self.lab.add_group({'name': 'Logical room', 'x': 100, 'y': 100})
        self.lab.add_node({'name': 'RackServer', 'kind': 'device', 'model': 'infra-server-1u',
                           'ports': 1, 'x': 100, 'y': 100, 'groupId': group['id']})
        code, created = self.api('/api/design/racks', 'POST', {
            'action': 'create', 'groupId': group['id'], 'name': 'Rack A', 'rackUnits': 12,
            'location': 'Row A', 'powerBudgetW': 1200,
        })
        self.assertEqual(code, 200)
        rid = created['selectedRackId']
        self.assertEqual(created['racks'][0]['rackUnits'], 12)
        code, mounted = self.api('/api/design/racks', 'POST', {
            'action': 'mount', 'rackId': rid, 'nodeId': 1, 'rackUnit': 12,
        })
        self.assertEqual(code, 200)
        self.assertEqual(mounted['racks'][0]['placements'][0]['unit'], 12)
        self.assertEqual(mounted['snapshot']['nodes'][0]['rackId'], rid)
