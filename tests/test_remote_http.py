import http.client
import json
import tempfile
import threading
import time
import unittest

from film_share.web_server import create_server
from tests.fake_cas import create_fake_cas


class RemoteHttpTests(unittest.TestCase):
    def test_authenticated_connect_worker_directory_and_resync(self):
        remote, remote_thread = create_fake_cas()
        with tempfile.TemporaryDirectory() as directory:
            server = create_server('127.0.0.1', 0, directory)
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            cookie, csrf = '', ''
            def request(route, data=None):
                nonlocal cookie, csrf
                connection = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=10)
                headers = {'Origin': f'http://127.0.0.1:{server.server_port}', 'Content-Type': 'application/json', 'Cookie': cookie, 'X-CSRF-Token': csrf}
                connection.request('GET' if data is None else 'POST', '/api/' + route, json.dumps(data) if data is not None else None, headers)
                response = connection.getresponse()
                if response.getheader('Set-Cookie'):
                    cookie = response.getheader('Set-Cookie').split(';')[0]
                result = json.loads(response.read())
                connection.close()
                return response.status, result
            try:
                self.assertEqual(request('remote/directory', {})[0], 401)
                _, session = request('setup', {'password': 'fixture-password'})
                csrf = session['csrf']
                self.assertEqual(request('connect', {'cas_base_url': f'http://127.0.0.1:{remote.server_port}', 'cas_token': 'fixture-token'})[0], 200)
                deadline = time.monotonic() + 12
                while True:
                    _, state = request('state')
                    if not state['remote']['active'] or time.monotonic() > deadline:
                        break
                    time.sleep(.1)
                self.assertFalse(state['remote']['active'])
                self.assertEqual(state['counts']['folders'], 8)
                self.assertEqual([a['status'] for a in state['remote']['accounts'] if a['enabled']], ['complete', 'complete'])
                self.assertNotIn('PRIVATE', str(state))
                self.assertNotIn('fixture-token', str(state))
                self.assertEqual(request('inventory')[1]['total'], 8)
                code, listing = request('remote/directory', {'drive': 'baidu', 'account': '百度演示账号', 'fid': 'tv'})
                self.assertEqual(code, 200)
                self.assertEqual(listing['folders'][0]['fid'], 'show')
                self.assertEqual(request('remote/directory', {'drive': 'quark', 'account': '不存在'})[0], 400)
                self.assertEqual(request('remote/link', {'drive': 'baidu', 'account': '百度演示账号', 'linked': False})[0], 200)
                self.assertEqual(request('inventory')[1]['total'], 4)
                self.assertEqual(request('remote/retry-failed', {})[0], 200)
                self.assertEqual(request('remote/sync', {})[0], 200)
                self.assertEqual(request('remote/cancel', {})[0], 200)
                self.assertEqual(request('connect', {'cas_token': 'wrong-token'})[0], 502)
                self.assertIsNone(request('state')[1]['probe'])
                self.assertEqual(request('inventory')[1]['total'], 0)
            finally:
                server.shutdown(); server.server_close(); worker.join()
                remote.shutdown(); remote.server_close(); remote_thread.join()
