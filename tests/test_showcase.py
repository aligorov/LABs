from contextlib import redirect_stdout, redirect_stderr
import io
import sys
import unittest
from unittest.mock import patch

from examples.showcase import build_showcase, build_work_full, lab_client
import test_audit_logic


class ShowcaseTests(unittest.TestCase):
    def run_example(self, module, setup):
        server = test_audit_logic.HttpAuditTests('test_initial_setup_and_gateway_status')
        self.addCleanup(server.doCleanups)
        server.setUp()
        if not setup:
            server.setup_admin()
        args = [module.__name__, server.base, '--no-start']
        if setup:
            args.append('--setup-admin')
        with patch.object(lab_client, 'getpass', return_value='fixture-password'), \
                patch.object(sys, 'argv', args), patch.object(server.lab, 'start') as start, \
                patch.object(server.lab.fabric, 'patch'), redirect_stdout(io.StringIO()):
            module.main()
            self.assertEqual(len(server.lab.graph['nodes']), len(module.NODES))
            self.assertEqual(len(server.lab.graph['links']), len(module.LINKS))
            scripts = {n[0]: n[7] for n in module.NODES if n[7]}
            self.assertEqual(scripts, {n['name']: n['script'] for n in server.lab.graph['nodes'] if n.get('script')})
            start.assert_not_called()
            if setup:
                args.remove('--setup-admin')
            errors = io.StringIO()
            with redirect_stderr(errors), self.assertRaises(SystemExit):
                module.main()
            self.assertIn('не пуст', errors.getvalue())
            self.assertEqual(len(server.lab.graph['nodes']), len(module.NODES))

    def test_showcase_first_setup(self):
        self.run_example(build_showcase, True)

    def test_work_full_login(self):
        self.run_example(build_work_full, False)

    def test_wait_rejects_timeout_and_script_errors(self):
        def api(path, timeout):
            return {'nodes': [{'id': 1, 'name': 'A', 'status': 'starting'}]}
        with patch('examples.showcase.lab_client.time.monotonic', side_effect=[0, 1, 2, 4]), \
                patch('examples.showcase.lab_client.time.sleep'), redirect_stdout(io.StringIO()), \
                self.assertRaisesRegex(RuntimeError, 'Истекло время'):
            lab_client.wait_ready(api, {'A': 1}, 3)
        with self.assertRaisesRegex(RuntimeError, 'fixture'):
            lab_client.wait_ready(lambda *a, **kw: {'nodes': [
                {'id': 1, 'name': 'A', 'status': 'running', 'scriptError': 'fixture'}
            ]}, {'A': 1}, 1)
