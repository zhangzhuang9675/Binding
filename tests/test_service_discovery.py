import json
import io
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import requests

from film_share import service_discovery as discovery
from film_share.resource_discovery import DiscoveryError


class DripBody:
    def __init__(self, parts):
        self.parts = parts


class ServiceDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.calls, self.responses = [], []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.respond()

            def do_POST(self):
                self.respond()

            def respond(self):
                length = int(self.headers.get('Content-Length', '0'))
                owner.calls.append({'method': self.command, 'path': self.path,
                                    'authorization': self.headers.get('Authorization'),
                                    'body': self.rfile.read(length).decode()})
                status, body, headers = owner.responses.pop(0) if owner.responses else (500, {}, {})
                raw = (b''.join(part for part, delay in body.parts) if isinstance(body, DripBody)
                       else body if isinstance(body, bytes) else json.dumps(body).encode())
                self.send_response(status)
                for key, value in {'Content-Type': 'application/json', 'Content-Length': str(len(raw)), **headers}.items():
                    if value is not None:
                        self.send_header(key, value)
                self.end_headers()
                try:
                    for part, delay in body.parts if isinstance(body, DripBody) else [(raw, 0)]:
                        self.wfile.write(part)
                        self.wfile.flush()
                        if delay:
                            threading.Event().wait(delay)
                except ConnectionError:
                    pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.thread.join)
        self.addCleanup(self.server.shutdown)
        self.base = f'http://127.0.0.1:{self.server.server_port}'

    def source(self, kind, **extra):
        return {'id': kind, 'name': '虚构服务', 'kind': kind, 'url': self.base,
                'enabled': True, **extra}

    def respond(self, value, status=200, **headers):
        self.responses.append((status, value, headers))

    def assert_error(self, code, operation):
        with self.assertRaises(DiscoveryError) as caught:
            operation()
        self.assertEqual(caught.exception.code, code)
        for secret in ('private-password', 'private-token', 'upstream-detail'):
            self.assertNotIn(secret, str(caught.exception))

    def test_configured_service_proxy_is_used_without_environment_proxy(self):
        source = self.source('pansousuo', proxy_url='http://127.0.0.1:10808')
        seen = []

        def fake_request(session, *args, **kwargs):
            seen.append((session.trust_env, dict(session.proxies)))
            return {'items': [], 'page': 1, 'totalPages': 1}

        with patch.object(discovery, '_request', side_effect=fake_request):
            result = discovery.search(source, '示例剧')
        self.assertEqual(result['items'], [])
        self.assertEqual(seen[0][0], False)
        self.assertEqual(seen[0][1]['http'], 'http://127.0.0.1:10808')
        self.assertEqual(seen[0][1]['https'], 'http://127.0.0.1:10808')

    def test_service_proxy_rejects_credentials_and_non_http_addresses(self):
        for proxy in ('https://127.0.0.1:10808', 'http://user:secret@127.0.0.1:10808',
                      'http://127.0.0.1:10808/path'):
            with self.subTest(proxy=proxy):
                with self.assertRaises(DiscoveryError) as caught:
                    discovery.search(self.source('pansousuo', proxy_url=proxy), '示例剧')
                self.assertEqual(caught.exception.code, 'unsafe_url')

    def test_cloudsaver_logs_in_and_accepts_string_and_object_cloudlinks(self):
        source = self.source('cloudsaver', username='demo', _password='private-password')
        self.respond({'success': True, 'data': {'token': 'private-token'}})
        self.respond({'success': True, 'data': [{'id': 'fictional', 'list': [
            {'title': '<mark>示例</mark>剧', 'content': '共24集 更新至8集', 'pubDate': '2026-11-01',
             'image': 'https://images.example.com/poster.jpg',
             'cloudLinks': ['https://pan.quark.cn/s/fictional',
                            {'link': 'https://pan.baidu.com/s/fictional', 'type': 'baiduPan'},
                            {'url': 'https://www.alipan.com/s/fictional', 'cloudType': 'aliyun'}]},
        ]}]})
        result = discovery.search(source, '示例 剧')
        self.assertEqual([call['path'] for call in self.calls],
                         ['/api/user/login', '/api/search?keyword=%E7%A4%BA%E4%BE%8B+%E5%89%A7&lastMessageId='])
        self.assertEqual(json.loads(self.calls[0]['body']), {'username': 'demo', 'password': 'private-password'})
        self.assertIsNone(self.calls[0]['authorization'])
        self.assertEqual(self.calls[1]['authorization'], 'Bearer private-token')
        item = result['items'][0]
        self.assertEqual(item['title'], '示例剧')
        self.assertEqual(item['description'], '共24集 更新至8集')
        self.assertEqual(item['cloud_links'], ['https://pan.quark.cn/s/fictional',
                                              'https://pan.baidu.com/s/fictional',
                                              'https://www.alipan.com/s/fictional'])
        self.assertEqual(item['cloud_type'], 'quark')
        self.assertEqual(item['pub_date'], '2026-11-01')
        self.assertEqual(item['poster_url'], 'https://images.example.com/poster.jpg')
        self.assertFalse(result['has_more'])
        self.assertIsNone(result['next_page'])
        self.assertNotIn('private-token', json.dumps(result))

    def test_expired_cloudsaver_token_reauthenticates_once(self):
        source = self.source('cloudsaver', username='demo', _password='private-password', _api_token='expired')
        self.respond({'message': 'upstream-detail'}, status=401)
        self.respond({'success': True, 'data': {'token': 'private-token'}})
        self.respond({'success': True, 'data': []})
        self.assertEqual(discovery.search(source, '示例剧')['items'], [])
        self.assertEqual([call['method'] for call in self.calls], ['GET', 'POST', 'GET'])
        self.assertEqual(self.calls[0]['authorization'], 'Bearer expired')
        self.assertEqual(self.calls[2]['authorization'], 'Bearer private-token')

    def test_cloudsaver_accepts_direct_source_item_data(self):
        source = self.source('cloudsaver', username='demo', _password='private-password')
        self.respond({'success': True, 'data': {'token': 'private-token'}})
        self.respond({'success': True, 'data': [
            {'title': '直接结果', 'cloudLinks': [{'url': 'https://pan.quark.cn/s/direct', 'cloudType': 'quark'}]}
        ]})
        result = discovery.search(source, '直接')
        self.assertEqual(result['items'][0]['url'], 'https://pan.quark.cn/s/direct')

    def test_cloudsaver_login_token_is_reused_only_for_same_secret_revision(self):
        source = self.source('cloudsaver', username='demo', _password='private-password',
                             _secret_revision='revision-one')
        self.respond({'success': True, 'data': {'token': 'private-token'}})
        self.respond({'success': True, 'data': []})
        self.respond({'success': True, 'data': []})
        discovery.search(source, '示例剧')
        discovery.search(source, '另一个')
        self.assertEqual([call['method'] for call in self.calls], ['POST', 'GET', 'GET'])

        changed = {**source, '_secret_revision': 'revision-two'}
        self.respond({'success': True, 'data': {'token': 'new-private-token'}})
        self.respond({'success': True, 'data': []})
        discovery.search(changed, '再一个')
        self.assertEqual([call['method'] for call in self.calls], ['POST', 'GET', 'GET', 'POST', 'GET'])

    def test_cloudsaver_failed_login_is_safe_and_does_not_search(self):
        self.respond({'success': False, 'message': 'private-password upstream-detail'})
        self.assert_error('auth_required', lambda: discovery.search(
            self.source('cloudsaver', username='demo', _password='private-password'), '示例剧'))
        self.assertEqual(len(self.calls), 1)

    def test_pansou_reads_all_merged_types_and_keeps_safe_evidence(self):
        self.respond({'code': 0, 'data': {'merged_by_type': {
            'quark': [{'url': 'https://pan.quark.cn/s/fictional', 'note': '示例剧 共24集', 'datetime': '2026-11-02'}],
            'baidu': [{'url': 'https://pan.baidu.com/s/fictional', 'note': '示例剧 百度'}],
            'aliyun': [{'url': 'https://www.alipan.com/s/fictional', 'note': '示例剧 阿里'}],
            'uc': [{'url': 'https://drive.uc.cn/s/fictional', 'note': '示例剧 UC'}],
            '123': [{'url': 'https://www.123pan.com/s/fictional', 'note': '示例剧 123'}],
            '115': [{'url': 'https://115.com/s/fictional', 'note': '示例剧 115'}],
            'tianyi': [{'url': 'https://cloud.189.cn/t/fictional', 'note': '示例剧 天翼'}],
            'xunlei': [{'url': 'https://pan.xunlei.com/s/fictional', 'note': '示例剧 迅雷'}],
            'evil': [{'url': 'https://pan.quark.cn.evil.test/s/stolen', 'note': '伪造网盘'}],
        }}})
        result = discovery.search(self.source('pansou', _api_token='private-token'), '示例剧')
        self.assertEqual([item['cloud_type'] for item in result['items']],
                         ['quark', 'baidu', 'aliyun', 'uc', '123', '115', 'tianyi', 'xunlei'])
        self.assertEqual(result['items'][0]['description'], '示例剧 共24集')
        from urllib.parse import parse_qs, urlsplit
        params = parse_qs(urlsplit(self.calls[0]['path']).query)
        self.assertEqual(params['kw'], ['示例剧'])
        self.assertEqual(params['res'], ['merge'])
        self.assertEqual(params['refresh'], ['false'])
        self.assertIn('baidu', params['cloud_types'][0])
        self.assertEqual(self.calls[0]['authorization'], 'Bearer private-token')

    def test_pansousuo_reads_baidu_and_quark_links_with_access_code(self):
        self.respond({'items': [
            {'title': '示例剧', 'pan': 'quark', 'share_url': 'https://pan.quark.cn/s/fictional',
             'access_code': 'abcd', 'description': '共24集'},
            {'title': '百度示例', 'pan': 'baidu', 'share_url': 'https://pan.baidu.com/s/baidu',
             'access_code': '1234'},
            {'title': '其他网盘', 'pan': 'aliyun', 'share_url': 'https://www.alipan.com/s/other'},
        ], 'page': 1, 'totalPages': 1})
        result = discovery.search(self.source('pansousuo'), '示例剧')
        self.assertEqual(len(result['items']), 2)
        self.assertEqual(result['items'][0]['cloud_type'], 'quark')
        self.assertEqual(result['items'][0]['url'], 'https://pan.quark.cn/s/fictional?pwd=abcd')
        self.assertEqual(result['items'][1]['cloud_type'], 'baidu')
        self.assertFalse(result['has_more'])
        self.assertEqual(result['next_page'], None)
        self.assertIn('q=%E7%A4%BA%E4%BE%8B%E5%89%A7', self.calls[0]['path'])

    def test_pansousuo_preserves_pagination(self):
        self.respond({'items': [{'title': '示例剧', 'pan': 'quark',
                                 'share_url': 'https://pan.quark.cn/s/fictional'}],
                       'page': 1, 'totalPages': 2})
        result = discovery.search(self.source('pansousuo'), '示例剧')
        self.assertTrue(result['has_more'])
        self.assertEqual(result['next_page'], 2)

    def test_pansousuo_probe_uses_read_only_search_request(self):
        self.respond({'items': [], 'page': 1, 'totalPages': 1})
        result = discovery.probe(self.source('pansousuo'))
        self.assertEqual(result['status'], 'available')
        self.assertIn('/api/search?q=&p=1', self.calls[0]['path'])

    def test_net_uses_configured_base_and_deduplicates_safe_urls(self):
        self.respond({'data': [
            {'title': '示例剧', 'url': 'https://pan.quark.cn/s/fictional', 'content': '更新至8集'},
            {'title': '重复', 'url': 'https://pan.quark.cn/s/fictional?utm_source=test'},
            {'title': '网页证据', 'url': 'https://public.example.com/resource/one',
             'content': 'https://pan.baidu.com/s/fictional'},
            {'title': '凭据网址', 'url': 'https://user:password@public.example.com/item'},
            {'title': '本机', 'url': 'http://127.0.0.1/private'},
            {'title': '令牌', 'url': 'https://public.example.com/item?token=private-token'},
        ]})
        result = discovery.search(self.source('net', url=self.base + '/gateway', _api_token='private-token'), '示例 剧')
        self.assertEqual(self.calls[0]['path'], '/gateway/task_suggestions?q=%E7%A4%BA%E4%BE%8B+%E5%89%A7&d=0')
        self.assertEqual(self.calls[0]['authorization'], 'Bearer private-token')
        self.assertEqual([item['title'] for item in result['items']], ['示例剧', '网页证据'])
        self.assertEqual(result['items'][1]['cloud_links'], ['https://pan.baidu.com/s/fictional'])

    def test_candidates_strip_credentials_and_preserve_share_passcodes(self):
        self.respond([
            {'title': 'private-password 示例', 'url': 'https://pan.quark.cn/s/fictional?pwd=1234',
             'content': 'private-token 资源说明'},
            {'title': 'fragment secret', 'url': 'https://public.example.com/item#access_token=unrelated-secret'},
            {'title': 'encoded secret', 'url': 'https://public.example.com/item?unrelated=private%2Dtoken'},
            {'title': 'userinfo evidence', 'url': 'https://user:pass@public.example.com/item'},
        ])
        result = discovery.search(self.source('net', _password='private-password', _api_token='private-token'), '示例')
        self.assertEqual(len(result['items']), 1)
        self.assertEqual(result['items'][0]['url'], 'https://pan.quark.cn/s/fictional?pwd=1234')
        self.assertNotIn('private-password', json.dumps(result))
        self.assertNotIn('private-token', json.dumps(result))

    def test_probes_authenticate_or_read_health_without_resource_keywords(self):
        self.respond({'success': True, 'data': {'token': 'private-token'}})
        cs = discovery.probe(self.source('cloudsaver', username='demo', _password='private-password'))
        self.respond({'status': 'ok', 'auth_enabled': False})
        ps = discovery.probe(self.source('pansou'))
        self.respond({'data': []})
        net = discovery.probe(self.source('net'))
        self.assertEqual([row['path'] for row in self.calls],
                         ['/api/user/login', '/api/health', '/task_suggestions?q=&d=0'])
        for health in (cs, ps, net):
            self.assertEqual(health['status'], 'available')
            self.assertEqual(health['content_type'], 'json')
            self.assertNotIn('private-token', json.dumps(health))

    def test_pansou_probe_reports_auth_required_when_health_requires_token(self):
        self.respond({'status': 'ok', 'auth_enabled': True})
        self.assert_error('auth_required', lambda: discovery.probe(self.source('pansou')))

    def test_unconfigured_disabled_and_unsafe_sources_never_connect(self):
        for source, code in [
            (self.source('net', url=''), 'unconfigured'),
            (self.source('cloudsaver'), 'unconfigured'),
            (self.source('net', enabled=False), 'disabled'),
            (self.source('unknown'), 'unsupported_source'),
            (self.source('net', url=self.base + '?token=private-token'), 'unsafe_url'),
            (self.source('net', url='https://user:private-password@example.com'), 'unsafe_url'),
            (self.source('net', _api_token='bad\r\nHeader: x'), 'unconfigured'),
        ]:
            with self.subTest(code=code, source=source['kind']):
                self.assert_error(code, lambda: discovery.search(source, '示例剧'))
        self.assertEqual(self.calls, [])

    def test_pagination_is_rejected_instead_of_replaying_first_page(self):
        for kind in ('cloudsaver', 'pansou', 'net'):
            source = self.source(kind, username='demo', _password='private-password')
            self.assert_error('unsupported_page', lambda: discovery.search(source, '示例剧', page=2))
        self.assertEqual(self.calls, [])

    def test_invalid_keywords_pages_and_malformed_responses_are_safe(self):
        source = self.source('net')
        for keyword in ('', 'x' * 201, None):
            self.assert_error('invalid_keyword', lambda: discovery.search(source, keyword))
        for page in (0, True, '1'):
            self.assert_error('invalid_page', lambda: discovery.search(source, '示例', page=page))
        for payload in (b'upstream-detail private-password', {'unexpected': []}, {'data': 'bad'}):
            self.respond(payload)
            self.assert_error('invalid_response', lambda: discovery.search(source, '示例'))

    def test_transport_rejects_redirects_auth_errors_and_oversized_bodies(self):
        source = self.source('net', _api_token='private-token')
        for status, body, headers, code in [
            (302, {}, {'Location': 'https://evil.test/steal'}, 'invalid_response'),
            (401, {'message': 'upstream-detail private-token'}, {}, 'auth_required'),
            (500, {'message': 'upstream-detail private-token'}, {}, 'network'),
            (200, b'x' * (2 * 1024 * 1024 + 1), {}, 'invalid_response'),
            (200, {}, {'Content-Type': 'text/html'}, 'invalid_response'),
        ]:
            self.respond(body, status=status, **headers)
            self.assert_error(code, lambda: discovery.search(source, '示例'))
        self.assertEqual(len(self.calls), 5)

    def test_proxy_environment_is_ignored_and_timeouts_are_safe(self):
        source = self.source('net')
        with patch.dict('os.environ', {'HTTP_PROXY': 'http://127.0.0.1:1', 'NO_PROXY': ''}):
            self.respond([])
            self.assertEqual(discovery.search(source, '示例')['items'], [])
        with patch('requests.Session.request', side_effect=requests.Timeout('private-token upstream-detail')):
            self.assert_error('timeout', lambda: discovery.search(source, '示例'))
        with patch('requests.Session.request', side_effect=requests.ConnectionError('upstream-detail')):
            self.assert_error('network', lambda: discovery.search(source, '示例'))

    def test_body_deadline_stops_a_delayed_byte_before_full_chunk_arrives(self):
        self.respond(DripBody([(b'[', .4), (b']', 0)]))
        started = time.monotonic()
        with patch.object(discovery, 'TOTAL_SECONDS', .1):
            self.assert_error('timeout', lambda: discovery.search(self.source('net'), '虚构'))
        self.assertLess(time.monotonic() - started, .3)

    def test_body_deadline_stops_continuous_chunk_header_drip(self):
        self.respond(DripBody([(part, .04) for part in (b'1', b';', b'x', b'=', b'a', b'b', b'c', b'd')]
                             + [(b'\r\n[\r\n1\r\n]\r\n0\r\n\r\n', 0)]),
                     **{'Content-Length': None, 'Transfer-Encoding': 'chunked'})
        started = time.monotonic()
        with patch.object(discovery, 'TOTAL_SECONDS', .1):
            self.assert_error('timeout', lambda: discovery.search(self.source('net'), '虚构'))
        self.assertLess(time.monotonic() - started, .25)

    def test_chunked_body_remains_supported_and_streamed_size_is_bounded(self):
        self.respond(b'2\r\n[]\r\n0\r\n\r\n',
                     **{'Content-Length': None, 'Transfer-Encoding': 'chunked'})
        self.assertEqual(discovery.search(self.source('net'), '虚构')['items'], [])
        self.respond(b'8\r\n[      ]\r\n0\r\n\r\n',
                     **{'Content-Length': None, 'Transfer-Encoding': 'chunked'})
        with patch.object(discovery, 'MAX_BYTES', 4):
            self.assert_error('invalid_response', lambda: discovery.search(self.source('net'), '虚构'))

    def test_unsupported_body_socket_layout_is_rejected_before_reading(self):
        response = requests.Response()
        response.status_code = 200
        response.headers = {'Content-Type': 'application/json', 'Content-Length': '2'}
        response.raw = io.BytesIO(b'[]')
        with patch('requests.Session.request', return_value=response):
            self.assert_error('invalid_response', lambda: discovery.search(self.source('net'), '虚构'))


if __name__ == '__main__':
    unittest.main()
