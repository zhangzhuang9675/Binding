import http.client
import json
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
from io import BytesIO
from urllib.parse import parse_qs, urlsplit, unquote

from film_share.web_server import create_server


class EngineProxyTests(unittest.TestCase):
    def setUp(self):
        self.requests = []
        requests = self.requests
        self.bodies = []
        bodies = self.bodies
        self.accounts = []
        accounts = self.accounts
        class Engine(BaseHTTPRequestHandler):
            def do_GET(self):
                path = urlsplit(self.path)
                requests.append((self.command, path.path, parse_qs(path.query), dict(self.headers)))
                if unquote(path.path) == '/':
                    body = b'<html><head><title>Transfer</title></head><body><script src="/static/app.js"></script><a href="/logout">Logout</a></body></html>'
                    mime = 'text/html'
                elif unquote(path.path) == '/data':
                    body = json.dumps({'success': True, 'data': {'accounts': accounts, 'tasklist': [], 'api_token': 'INTERNAL-SECRET'}}).encode()
                    mime = 'application/json'
                elif path.path == '/redirect':
                    self.send_response(302); self.send_header('Location', '/'); self.end_headers(); return
                else:
                    body, mime = b'console.log("ok")', 'text/javascript'
                self.send_response(200); self.send_header('Content-Type', mime); self.end_headers(); self.wfile.write(body)
            def do_POST(self):
                path = urlsplit(self.path)
                requests.append((self.command, path.path, parse_qs(path.query), dict(self.headers)))
                raw = self.rfile.read(int(self.headers.get('Content-Length', '0')))
                bodies.append(json.loads(raw))
                if path.path == '/update':
                    accounts[:] = json.loads(raw).get('accounts', accounts)
                self.send_response(200); self.send_header('Content-Type', 'text/event-stream' if path.path == '/run_script_now' else 'application/json'); self.end_headers()
                self.wfile.write(b'data: done\n\n' if path.path == '/run_script_now' else b'{"success":true}')
            def log_message(self, *_):
                pass
        self.remote = ThreadingHTTPServer(('127.0.0.1', 0), Engine)
        self.remote_thread = threading.Thread(target=self.remote.serve_forever, daemon=True); self.remote_thread.start()
        self.temp = tempfile.TemporaryDirectory()
        credentials = Path(self.temp.name) / 'credentials.json'
        credentials.write_text(json.dumps({'base_url': f'http://127.0.0.1:{self.remote.server_port}', 'token': 'INTERNAL-SECRET'}))
        with patch.dict(os.environ, {'BINDING_ENGINE_FILE': str(credentials)}):
            self.server = create_server('127.0.0.1', 0, str(Path(self.temp.name) / 'data'))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True); self.thread.start()
        self.cookie, self.csrf = '', ''

    def tearDown(self):
        self.server.shutdown(); self.server.server_close(); self.thread.join()
        self.remote.shutdown(); self.remote.server_close(); self.remote_thread.join()
        self.temp.cleanup()

    def request(self, route, data=None, headers=None):
        c = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
        c.request('POST' if data is not None else 'GET', route, json.dumps(data) if data is not None else None,
                  {'Origin': f'http://127.0.0.1:{self.server.server_port}', 'Content-Type': 'application/json', 'Cookie': self.cookie, 'X-CSRF-Token': self.csrf, **(headers or {})})
        r = c.getresponse(); body = r.read(); status, result_headers = r.status, dict(r.getheaders())
        if r.getheader('Set-Cookie'): self.cookie = r.getheader('Set-Cookie').split(';')[0]
        c.close(); return status, body, result_headers

    def login(self):
        code, body, _ = self.request('/api/setup', {'password': 'fixture-password'})
        self.assertEqual(code, 200); self.csrf = json.loads(body)['csrf']

    def test_protected_html_and_assets_prefix_and_no_cookie_forwarding(self):
        self.assertEqual(self.request('/transfer/')[0], 401)
        self.login()
        status, body, headers = self.request('/transfer/')
        self.assertEqual(status, 200)
        self.assertIn(b'/transfer/static/app.js', body)
        self.assertIn(b'XMLHttpRequest', body)
        self.assertIn(b'X-CSRF-Token', body)
        self.assertNotIn(b'INTERNAL-SECRET', body)
        self.assertEqual(headers['X-Frame-Options'], 'SAMEORIGIN')
        self.assertEqual(self.request('/transfer/static/app.js')[0], 200)
        forwarded = next(row for row in self.requests if row[1] == '/static/app.js')
        self.assertNotIn('token', forwarded[2])
        self.assertEqual(forwarded[3]['Authorization'], 'Bearer INTERNAL-SECRET')
        self.assertNotIn('Cookie', forwarded[3])
        self.assertNotIn('X-CSRF-Token', forwarded[3])

    def test_write_csrf_origin_stream_and_safe_redirect(self):
        self.login()
        self.assertEqual(self.request('/transfer/update', {}, {'X-CSRF-Token': ''})[0], 403)
        self.assertEqual(self.request('/transfer/update', {}, {'Origin': 'http://evil.example'})[0], 403)
        code, body, _ = self.request('/transfer/run_script_now', {'tasklist': [{'taskname': 'example'}]})
        self.assertEqual(code, 200); self.assertEqual(body, b'data: done\n\n')
        code, body, _ = self.request('/api/engine-runs')
        self.assertEqual(code, 200)
        self.assertEqual(len(json.loads(body)['items']), 1)
        code, _, headers = self.request('/transfer/redirect')
        self.assertEqual(code, 302); self.assertEqual(headers['Location'], '/transfer/')
        self.assertEqual(self.request('/transfer/../data')[0], 400)

    def test_run_script_now_rejects_empty_or_malformed_tasklists(self):
        self.login()
        for payload in ({}, {'tasklist': []}, {'tasklist': ['bad']}):
            code, _, _ = self.request('/transfer/run_script_now', payload)
            self.assertEqual(code, 400)
        self.assertEqual([row for row in self.requests if row[1] == '/run_script_now'], [])

    def test_internal_connection_not_editable_or_disclosed(self):
        self.login()
        code, body, _ = self.request('/api/state')
        self.assertEqual(code, 200)
        state = json.loads(body)
        self.assertTrue(state['engine']['bundled'])
        self.assertNotIn('INTERNAL-SECRET', str(state))
        self.assertEqual(self.request('/api/settings', {'cas_base_url': 'http://evil.example'})[0], 400)
        self.assertNotIn(b'INTERNAL-SECRET', self.request('/transfer/data')[1])
        self.assertNotIn(b'INTERNAL-SECRET', self.request('/transfer/d%61ta')[1])
        for route in ('/transfer/api/db/table/users/rows', '/transfer/api/db/table/app_config/rows', '/transfer/api/db/exec'):
            self.assertEqual(self.request(route, {} if route.endswith('exec') else None)[0], 400)
        self.assertEqual(self.request('/transfer/upd%61te', {'webui': {'password': 'must-strip'}, 'accounts': []})[0], 200)
        self.assertNotIn('webui', self.bodies[-1])

    def test_stream_idle_has_no_timeout_and_failure_stays_valid_sse(self):
        from unittest.mock import Mock
        from film_share.engine_proxy import proxy_request
        response = Mock(status=200)
        response.getheader.return_value = 'text/event-stream'
        response.read1.side_effect = TimeoutError('private-details')
        connection = Mock()
        engine = Mock()
        engine.open.return_value = connection, response, '/run_script_now'
        handler = Mock(command='POST', path='/transfer/run_script_now', headers={})
        handler.wfile = BytesIO()
        proxy_request(handler, engine, {'csrf': 'fixture'}, b'{"tasklist":[{"taskname":"fictional"}]}')
        response.fp.raw._sock.settimeout.assert_called_once_with(None)
        handler.respond.assert_not_called()
        handler.send_response.assert_called_once_with(200)
        self.assertIn(b'event: binding-error', handler.wfile.getvalue())
        self.assertNotIn(b'private-details', handler.wfile.getvalue())

    def test_terminal_source_failure_is_recorded_as_failed_engine_run(self):
        from unittest.mock import Mock
        from film_share.engine_proxy import proxy_request

        response = Mock(status=200)
        response.getheader.return_value = 'text/event-stream'
        response.read1.side_effect = ['data: 来源链接已失效，跳过本轮\n\n'.encode(), b'data: [DO', b'NE]\n\n', b'']
        response.fp.raw._sock = Mock()
        connection = Mock()
        engine = Mock()
        engine.open.return_value = connection, response, '/api/binding/admin/run'
        runs = Mock()
        runs.start.return_value = 17
        handler = Mock(command='POST', path='/api/engine/api/binding/admin/run', headers={})
        handler.wfile = BytesIO()

        proxy_request(handler, engine, {'csrf': 'fixture'},
                      b'{"tasklist":[{"taskname":"fictional"}]}', run_store=runs)

        runs.finish.assert_called_once()
        self.assertEqual(runs.finish.call_args.args[:2], (17, 'failed'))
        self.assertIn('来源链接已失效', runs.finish.call_args.args[2])

    def test_incomplete_preflight_is_recorded_as_waiting_verification(self):
        from unittest.mock import Mock
        from film_share.engine_proxy import proxy_request

        response = Mock(status=200)
        response.getheader.return_value = 'text/event-stream'
        response.read1.side_effect = ['data: 目标目录未核实\n\n'.encode(), b'data: [DONE]\n\n', b'']
        response.fp.raw._sock = Mock()
        connection = Mock()
        engine = Mock()
        engine.open.return_value = connection, response, '/api/binding/admin/run'
        runs = Mock()
        runs.start.return_value = 19
        handler = Mock(command='POST', path='/api/engine/api/binding/admin/run', headers={})
        handler.wfile = BytesIO()

        proxy_request(handler, engine, {'csrf': 'fixture'}, b'{"tasklist":[{"taskname":"fictional"}]}', run_store=runs)

        self.assertEqual(runs.finish.call_args.args[:2], (19, 'waiting_verification'))
        self.assertEqual(runs.finish.call_args.kwargs['phase'], 'destination_scan')
        self.assertTrue(runs.finish.call_args.kwargs['retryable'])

    def test_account_save_automatically_discovers_without_manual_connect(self):
        self.login()
        self.assertEqual(self.request('/transfer/update', {'accounts': [{'name': '测试账号', 'drive_type': 'quark', 'enabled': True, 'cookie': 'TEST-COOKIE'}]})[0], 200)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            state = json.loads(self.request('/api/state')[1])
            if state['remote']['accounts']:
                break
            time.sleep(.05)
        self.assertEqual(state['remote']['accounts'][0]['account'], '测试账号')
        self.assertTrue(state['remote']['accounts'][0]['linked'])
        self.assertNotIn('TEST-COOKIE', str(state))

    def test_native_gateway_auth_csrf_and_existing_refresh_route(self):
        route = '/api/engine/api/binding/admin/config'
        self.assertEqual(self.request(route)[0], 401)
        self.login()
        self.assertEqual(self.request(route, {}, {'X-CSRF-Token': ''})[0], 403)
        self.assertEqual(self.request(route, {'patch': {'accounts': []}, 'revision': 'fixture'})[0], 200)
        forwarded = next(row for row in self.requests if row[1] == '/api/binding/admin/config')
        self.assertEqual(forwarded[3]['Authorization'], 'Bearer INTERNAL-SECRET')
        self.assertNotIn('Cookie', forwarded[3])
        self.assertEqual(self.request('/api/engine/api/db/exec', {})[0], 400)
        self.assertEqual(self.request('/api/engine/../data')[0], 400)
        with patch.object(self.server.app, 'refresh_engine', return_value={'refreshed': True}) as refresh:
            code, body, _ = self.request('/api/engine/refresh', {})
            self.assertEqual(code, 200)
            self.assertTrue(json.loads(body)['refreshed'])
            refresh.assert_called_once()
        self.assertFalse(any(row[1] == '/refresh' for row in self.requests))
