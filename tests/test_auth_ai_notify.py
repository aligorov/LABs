import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ai_agent import AiAssistant
from auth_notify import AuthError, AuthManager, NotificationManager
from lab_store import LabStore
from workspaces_share import WorkspaceShareManager


class _FakeMcp:
    def _call_tool(self, name, args):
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


if __name__ == '__main__':
    unittest.main()
