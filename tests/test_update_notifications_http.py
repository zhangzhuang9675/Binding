import http.client
import json
import tempfile
import threading
import unittest

from film_share.web_server import create_server


class UpdateNotificationHttp(unittest.TestCase):
    def test_notification_routes_require_session_and_csrf_and_preserve_empty_state(self):
        with tempfile.TemporaryDirectory() as directory:
            server = create_server(port=0, data_dir=directory)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            connection = http.client.HTTPConnection('localhost', server.server_port, timeout=10)
            origin = f'http://localhost:{server.server_port}'
            try:
                connection.request('GET', '/api/update-notifications')
                response = connection.getresponse()
                self.assertEqual(response.status, 401)
                response.read()
                connection.request('POST', '/api/setup', json.dumps({'password': 'fixture-only-password'}),
                                   {'Origin': origin, 'Content-Type': 'application/json'})
                response = connection.getresponse()
                cookie = response.getheader('Set-Cookie').split(';')[0]
                session = json.loads(response.read())
                connection.request('GET', '/api/update-notifications', headers={'Cookie': cookie})
                response = connection.getresponse()
                self.assertEqual(response.status, 200)
                state = json.loads(response.read())
                self.assertEqual(state['subscriptions'], [])
                self.assertEqual(state['batches'], [])
                connection.request('POST', '/api/update-notifications/process', '{}',
                                   {'Origin': origin, 'Content-Type': 'application/json', 'Cookie': cookie})
                response = connection.getresponse()
                self.assertEqual(response.status, 403)
                response.read()
                connection.request('POST', '/api/update-notifications/configure', '{}',
                                   {'Origin': origin, 'Content-Type': 'application/json', 'Cookie': cookie,
                                    'X-CSRF-Token': session['csrf']})
                response = connection.getresponse()
                self.assertEqual(response.status, 400)
                self.assertIn('error', json.loads(response.read()))
            finally:
                connection.close()
                server.shutdown()
                server.server_close()
                thread.join(2)


if __name__ == '__main__':
    unittest.main()
