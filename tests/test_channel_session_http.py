import http.client
import json
import tempfile
import threading
import unittest

from film_share.web_server import create_server
from film_share.sender_transport import SenderClient, SenderLeaseLost


class ChannelSessionHTTPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.server = create_server('127.0.0.1', 0, self.temp.name)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f'http://127.0.0.1:{self.server.server_port}'
        self.client = SenderClient(self.base, self.server.app.pair_sender_agent()['token'])
        self.client.instance_id = 'session-worker'
        self.client.heartbeat('idle')

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()

    def request(self, path, body=None, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
        conn.request('GET' if body is None else 'POST', path, None if body is None else json.dumps(body),
                     {'Origin': self.base, 'Content-Type': 'application/json', **(headers or {})})
        response = conn.getresponse()
        result = response.status, json.loads(response.read()), response.getheader('Set-Cookie')
        conn.close()
        return result

    def test_admin_command_needs_session_csrf_and_rejects_arbitrary_parameters(self):
        self.assertEqual(self.request('/api/xiaohongshu/login', {})[0], 401)
        _, setup, cookie = self.request('/api/setup', {'password': 'fictional-password'})
        headers = {'Cookie': cookie.split(';')[0], 'X-CSRF-Token': setup['csrf']}
        self.assertEqual(self.request('/api/xiaohongshu/login', {}, {**headers, 'X-CSRF-Token': 'wrong'})[0], 403)
        self.assertEqual(self.request('/api/xiaohongshu/login', {'url': 'https://evil.example'}, headers)[0], 400)
        status, command, _ = self.request('/api/xiaohongshu/login', {}, headers)
        self.assertEqual(status, 200)
        self.assertEqual(self.client.xhs_command(), {'id': command['id'], 'action': 'open_login'})
        self.client.xhs_finish({'id': command['id'], 'status': 'done'})
        self.assertIsNone(self.client.xhs_command())

    def test_reports_require_current_pairing_and_lease_and_gate_real_http_claims(self):
        self.assertEqual(self.request('/api/agent/xiaohongshu/command')[0], 401)
        app = self.server.app
        group = app.save_group({'channel': 'xiaohongshu', 'name': 'Fictional group', 'identifier': 'fictional-1'})
        job = app.delivery_enqueue({'group_ids': [group['id']], 'message': {'title': 'fictional', 'text': 'test'}})[0]
        self.assertIsNone(self.client.next_job())
        self.client.xhs_report({'status': 'logged_in', 'calibrated': True})
        self.assertEqual(self.client.next_job()['id'], job['id'])
        self.client.finish({'id': job['id'], 'status': 'unknown', 'error': 'verify first'})
        self.client.xhs_report({'status': 'logged_out', 'calibrated': True})
        self.assertEqual(app.state()['xiaohongshu']['status'], 'expired')
        self.assertEqual(app.deliveries.get(job['id'])['status'], 'unknown')
        app.pair_sender_agent()
        with self.assertRaises(SenderLeaseLost):
            self.client.xhs_report({'status': 'logged_in', 'calibrated': True})
