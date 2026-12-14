import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ai_agent import AiAssistant
from auth_notify import AuthError, AuthManager, NotificationManager
from lab_store import LabStore
from mcp_server import McpServer
from workspaces_share import WorkspaceShareManager


class _FakeMcp:
    def _call_tool(self, name, args, *, user_role=None, use_gateway=True):
        return {'content': [{'type': 'text', 'text': json.dumps({'tool': name, 'ok': True})}]}


class _FakeLab:
    def __init__(self):
        self.mcp = _FakeMcp()


class AuthNotifyWorkspaceAiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = LabStore(Path(self.tmp.name))
        self.notifier = NotificationManager(self.store)
        self.auth = AuthManager(self.store, notifier=self.notifier)
        self.ws = WorkspaceShareManager(self.store, notifier=self.notifier)

    def tearDown(self):
        self.notifier.close()
        self.tmp.cleanup()

    def test_auth_setup_login_rbac_and_last_admin_guard(self):
        self.assertFalse(self.auth.has_users())
        admin, sid1, csrf1 = self.auth.setup_initial_admin('admin', 'StrongPass123', 'Главный админ', 'a@b.ru')
        self.assertTrue(self.auth.has_users())
        self.assertEqual(admin['role'], 'admin')

        # Second setup must fail with 409
        with self.assertRaises(AuthError) as ctx:
            self.auth.setup_initial_admin('admin2', 'StrongPass123')
        self.assertEqual(ctx.exception.status, 409)

        # Cookie auth works
        user, csrf, kind = self.auth.authenticate_request({'Cookie': f'nf_session={sid1}'})
        self.assertEqual(user['username'], 'admin')
        self.assertEqual(csrf, csrf1)
        self.assertEqual(kind, 'cookie')

        # Cannot downgrade or delete the last admin
        with self.assertRaises(AuthError):
            self.auth.update_user(admin['id'], {'role': 'viewer'}, admin)
        with self.assertRaises(AuthError):
            self.auth.delete_user(admin['id'], admin)

        # Create viewer & test bearer token + RBAC
        viewer = self.auth.create_user({'username': 'guest1', 'password': 'Password1', 'role': 'viewer'}, actor='admin')
        self.assertTrue(self.auth.has_min_role(viewer, 'viewer'))
        self.assertFalse(self.auth.has_min_role(viewer, 'operator'))
        tok = self.auth.rotate_api_token(viewer['id'])['token']
        u2, _, kind2 = self.auth.authenticate_request({'Authorization': f'Bearer {tok}'})
        self.assertEqual(u2['username'], 'guest1')
        self.assertEqual(kind2, 'bearer')

        # Logout invalidates session
        self.auth.logout(sid1)
        u3, _, _ = self.auth.authenticate_request({'Cookie': f'nf_session={sid1}'})
        self.assertIsNone(u3)

    def test_login_rate_limiter_blocks_bruteforce(self):
        self.auth.setup_initial_admin('admin', 'StrongPass123')
        for _ in range(8):
            with self.assertRaises(AuthError) as ctx:
                self.auth.login('admin', 'wrongpass', ip='10.0.0.9')
            self.assertEqual(ctx.exception.status, 401)
        with self.assertRaises(AuthError) as ctx:
            self.auth.login('admin', 'StrongPass123', ip='10.0.0.9')
        self.assertEqual(ctx.exception.status, 429)

    def test_notifications_secret_masking_preserved(self):
        self.notifier.update_config({
            'smtp': {'enabled': True, 'host': 'smtp.example.com', 'port': 465, 'security': 'ssl', 'password': 'secret-smtp-pw', 'toAddrs': 'a@b.ru'},
            'telegram': {'enabled': True, 'botToken': '123:SECRET_TG', 'chatId': '-100123'},
        })
        pub = self.notifier.get_public_config()
        self.assertEqual(pub['smtp']['password'], '********')
        self.assertTrue(pub['smtp']['hasPassword'])
        self.assertEqual(pub['telegram']['botToken'], '********')
        self.assertTrue(pub['telegram']['hasBotToken'])

        # Updating other fields with masked placeholder preserves real secrets
        self.notifier.update_config({
            'smtp': {'password': '********', 'port': 587},
            'telegram': {'botToken': '********', 'chatId': '-100999'},
        })
        self.assertEqual(self.notifier.config['smtp']['password'], 'secret-smtp-pw')
        self.assertEqual(self.notifier.config['telegram']['botToken'], '123:SECRET_TG')
        self.assertEqual(self.notifier.config['telegram']['chatId'], '-100999')

    def test_personal_workspaces_isolated_and_share_comments(self):
        u1 = {'id': 'u1', 'username': 'alice', 'role': 'engineer'}
        u2 = {'id': 'u2', 'username': 'bob', 'role': 'viewer'}
        self.ws.personal_add_node('u1', {'name': 'ALICE-SW1', 'kind': 'device', 'model': 'eltex-mes2324p'})
        self.ws.personal_add_node('u2', {'name': 'BOB-AP1', 'kind': 'device', 'model': 'unifi-u7-pro'})
        g1 = self.ws.snapshot_user_graph('u1')
        g2 = self.ws.snapshot_user_graph('u2')
        self.assertEqual([n['name'] for n in g1['nodes']], ['ALICE-SW1'])
        self.assertEqual([n['name'] for n in g2['nodes']], ['BOB-AP1'])

        # Create comment-enabled share link on Alice's graph
        sh = self.ws.create_share(u1, {'title': 'Схема Алисы', 'scope': 'personal', 'permission': 'comment'})
        view = self.ws.get_shared_view(sh['token'], {'nodes': [], 'links': [], 'groups': [], 'notes': []})
        self.assertEqual(view['lab']['nodes'][0]['name'], 'ALICE-SW1')

        # Guest posts a review comment
        c = self.ws.add_share_comment(sh['token'], {'author': 'Заказчик', 'text': 'Добавьте резервный аплинк', 'targetLabel': 'ALICE-SW1'})
        self.assertFalse(c['resolved'])
        self.ws.update_share_comment(sh['token'], c['id'], {'resolved': True}, u1)
        view2 = self.ws.get_shared_view(sh['token'], {'nodes': [], 'links': [], 'groups': [], 'notes': []})
        self.assertTrue(view2['comments'][0]['resolved'])

        # View-only link rejects comments with 403
        sh_view = self.ws.create_share(u1, {'title': 'Только просмотр', 'scope': 'personal', 'permission': 'view'})
        with self.assertRaises(AuthError) as ctx:
            self.ws.add_share_comment(sh_view['token'], {'author': 'Гость', 'text': 'Привет'})
        self.assertEqual(ctx.exception.status, 403)

    def test_ai_assistant_rbac_and_mcp_tool_loop(self):
        ai = AiAssistant(self.store, _FakeLab())
        ai.update_config({'provider': 'openai', 'baseUrl': 'https://api.openai.com/v1', 'apiKey': 'sk-secret', 'model': 'gpt-4o-mini'})
        pub = ai.get_public_config()
        self.assertEqual(pub['apiKey'], '********')

        viewer_tools = {t['function']['name'] for t in ai._openai_tools_for_role('viewer')}
        self.assertIn('lab_design_audit', viewer_tools)
        self.assertNotIn('lab_node_power', viewer_tools)

        # Simulate 2-step OpenAI tool_calls -> final assistant reply
        responses = [
            {
                'model': 'gpt-4o-mini',
                'choices': [{
                    'message': {
                        'role': 'assistant',
                        'content': '',
                        'tool_calls': [{'id': 'tc1', 'type': 'function', 'function': {'name': 'lab_design_audit', 'arguments': '{}'}}],
                    }
                }],
            },
            {
                'model': 'gpt-4o-mini',
                'choices': [{'message': {'role': 'assistant', 'content': 'Аудит завершён: критических ошибок нет.'}}],
            },
        ]
        with mock.patch.object(ai, '_http_json', side_effect=responses):
            res = ai.chat([{'role': 'user', 'content': 'Проверь схему'}], user_role='viewer')
        self.assertIn('Аудит завершён', res['reply'])
        self.assertEqual(len(res['toolCalls']), 1)
        self.assertEqual(res['toolCalls'][0]['name'], 'lab_design_audit')
        self.assertTrue(res['toolCalls'][0]['ok'])

    @staticmethod
    def _ai_tool_turn(count):
        calls = [{'id': f'tc{i}', 'type': 'function',
                  'function': {'name': 'lab_design_audit', 'arguments': '{}'}} for i in range(count)]
        return {'choices': [{'message': {'content': '', 'tool_calls': calls}}]}

    def test_ai_has_one_time_budget_for_all_steps(self):
        ai = AiAssistant(self.store, _FakeLab())
        messages = [{'role': 'user', 'content': 'test'}]
        with mock.patch('ai_agent.time.monotonic', side_effect=[100, 100, 110, 110, 156, 161]), \
                mock.patch.object(ai, '_http_json', side_effect=[
                    self._ai_tool_turn(1), {'choices': [{'message': {'content': 'late'}}]}]) as provider:
            with self.assertRaisesRegex(RuntimeError, 'Истекло'):
                ai.chat(messages)
        self.assertEqual([item.kwargs['timeout'] for item in provider.call_args_list], [60, 4])

    def test_ai_ignores_tool_calls_when_tools_are_disabled(self):
        lab = _FakeLab()
        ai = AiAssistant(self.store, lab)
        ai.update_config({'useMcpTools': False})
        messages = [{'role': 'user', 'content': 'Проверь схему'}]
        with mock.patch.object(ai, '_http_json', return_value=self._ai_tool_turn(1)) as provider:
            with mock.patch.object(lab.mcp, '_call_tool') as tool:
                response = ai.chat(messages)
        self.assertEqual(response['toolCalls'], [])
        provider.assert_called_once()
        self.assertNotIn('tools', provider.call_args.kwargs['payload'])
        tool.assert_not_called()

    def test_ai_limits_tool_calls_and_results_together(self):
        lab = _FakeLab()
        ai = AiAssistant(self.store, lab)
        messages = [{'role': 'user', 'content': 'Проверь схему'}]
        responses = [self._ai_tool_turn(9), {'choices': [{'message': {'content': 'Готово'}}]}]
        with mock.patch.object(ai, '_http_json', side_effect=responses) as provider:
            with mock.patch.object(lab.mcp, '_call_tool', wraps=lab.mcp._call_tool) as tool:
                result = ai.chat(messages)
        history = provider.call_args_list[1].kwargs['payload']['messages']
        call_ids = [call['id'] for call in history[2]['tool_calls']]
        result_ids = [message['tool_call_id'] for message in history[3:]]
        self.assertEqual(call_ids, [f'tc{i}' for i in range(8)])
        self.assertEqual(call_ids, result_ids)
        self.assertEqual(len(result['toolCalls']), len(result_ids))
        tool.assert_called_with('lab_design_audit', {}, user_role='viewer', use_gateway=False)

    def test_mcp_catalog_keeps_monitoring_tools_with_gateway(self):
        gateway_tools = [
            {'name': 'mikrotik_get_logs', 'description': 'Gateway logs', 'inputSchema': {'type': 'object'}},
            {'name': 'real_network_topology', 'description': 'Foreign definition', 'inputSchema': {'type': 'object'}},
        ]
        gateway = SimpleNamespace(ready=True, list_tools=mock.Mock(return_value=gateway_tools))
        mcp = McpServer(SimpleNamespace(state=Path(self.tmp.name), store=self.store, gateway=gateway))
        request = {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}
        catalog = {tool['name']: tool for tool in mcp.handle_rpc(request)['result']['tools']}
        self.assertIn('lab_topology', catalog)
        self.assertIn('real_snmp_inspect', catalog)
        self.assertNotEqual(catalog['real_network_topology']['description'], 'Foreign definition')
        self.assertEqual(catalog['mikrotik_get_logs']['description'], 'Gateway logs')

        monitor = {tool['name'] for tool in mcp.handle_rpc(request, user_role='monitor')['result']['tools']}
        self.assertIn('real_network_topology', monitor)
        self.assertNotIn('lab_topology', monitor)
        self.assertNotIn('mikrotik_get_logs', monitor)

    def test_mcp_monitor_cli_dispatch_is_read_only(self):
        real = SimpleNamespace(run_cli=mock.Mock(return_value='diagnostic'))
        mcp = McpServer(SimpleNamespace(state=Path(self.tmp.name), store=self.store, real=real))
        request = {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {
            'name': 'real_routeros_cli', 'arguments': {'slot': 1, 'command': '/ip/address/print'},
        }}
        self.assertFalse(mcp.handle_rpc(request, user_role='monitor')['result']['isError'])
        real.run_cli.assert_called_once_with(1, '/ip/address/print', read_only=True)
        real.run_cli.reset_mock()
        self.assertIn('error', mcp.handle_rpc(request, user_role='viewer'))
        real.run_cli.assert_not_called()

    def test_mcp_sse_delivery_is_bound_to_session_owner(self):
        mcp = McpServer(SimpleNamespace(state=Path(self.tmp.name), store=self.store))
        session, responses = mcp.open_sse_session(owner=('user', 'alice'))
        ping = {'jsonrpc': '2.0', 'id': 5, 'method': 'ping'}
        self.assertIsNone(mcp.post_sse_message(session, ping, owner=('user', 'bob')))
        self.assertTrue(responses.empty())
        self.assertTrue(mcp.post_sse_message(session, ping, owner=('user', 'alice')))
        self.assertEqual(responses.get_nowait()['id'], 5)

    def test_mcp_topology_reports_ip_output_from_running_pc(self):
        lab = SimpleNamespace(state=Path(self.tmp.name), store=self.store,
                              snapshot=lambda **_: {'nodes': [{'id': 1, 'kind': 'pc', 'status': 'running',
                                                           'name': 'PC1', 'ports': [1]}], 'links': []},
                              pc_command=lambda slot, command: {'output': '192.0.2.15\n'})
        self.assertEqual(McpServer(lab)._build_topology()['l3']['PC1'], {'ip': '192.0.2.15'})


if __name__ == '__main__':
    unittest.main()
