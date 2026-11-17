import http.client
import json
import tempfile
import threading
import unittest
from unittest.mock import patch

from film_share.web_server import create_server


class MigrationAssociationHttpTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.server = create_server('127.0.0.1', 0, self.temp.name)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.connection = http.client.HTTPConnection('localhost', self.server.server_port, timeout=10)
        self.headers = {'Origin': f'http://localhost:{self.server.server_port}',
                        'Content-Type': 'application/json'}

    def tearDown(self):
        self.connection.close()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)
        self.temp.cleanup()

    def request(self, method, path, payload=None):
        body = '' if payload is None else json.dumps(payload)
        self.connection.request(method, path, body, self.headers)
        response = self.connection.getresponse()
        cookie = response.getheader('Set-Cookie')
        if cookie:
            self.headers['Cookie'] = cookie.split(';', 1)[0]
        value = json.loads(response.read() or '{}')
        if value.get('csrf'):
            self.headers['X-CSRF-Token'] = value['csrf']
        return response.status, value

    def test_migration_review_route_is_protected_and_does_not_expose_engine_secrets(self):
        status, value = self.request('GET', '/api/migration-associations')
        self.assertEqual(status, 401)
        status, setup = self.request('POST', '/api/setup', {'password': 'fixture-only-password'})
        self.assertEqual(status, 200)
        self.server.app.save_settings({'cas_base_url': 'http://127.0.0.1:5005',
                                       'cas_token': 'PRIVATE-SERVICE-TOKEN',
                                       'baidu_save_path': '/影视'})
        task = {'taskname': '示例剧', 'account_name': '百度账号',
                'shareurl': 'https://pan.baidu.com/s/source', 'savepath': '/影视/示例剧',
                'cookie': 'PRIVATE-COOKIE', 'token': 'PRIVATE-TOKEN'}
        snapshot = {'accounts': [{'name': '百度账号', 'drive_type': 'baidu', 'enabled': True}],
                    'tasklist': [task]}
        with patch.object(self.server.app, '_read_transfer_data', return_value=snapshot), \
             patch.object(self.server.app.transfer_links, 'task_reader', return_value=snapshot):
            resource = self.server.app.save_resource({
                'title': '示例剧', 'year': 2026, 'season': 1, 'source_page': '',
                'description': '第1集', 'baidu_url': task['shareurl'], 'quark_url': '',
                'baidu_folder': '示例剧', 'quark_folder': '', 'poster_url': ''})
            status, value = self.request('GET', '/api/migration-associations')
        self.assertEqual(status, 200)
        self.assertEqual(value['status'], 'ready')
        self.assertEqual(value['tasks'][0]['status'], 'suggested')
        self.assertNotIn('PRIVATE-COOKIE', json.dumps(value))
        self.assertNotIn('PRIVATE-TOKEN', json.dumps(value))
        self.assertNotIn('PRIVATE-SERVICE-TOKEN', json.dumps(value))
