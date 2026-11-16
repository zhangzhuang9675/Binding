import io
import json
import socket
import threading
import time
import unittest
from email.message import Message
from http.client import HTTPResponse
from unittest.mock import patch

from film_share import hot_titles
from film_share.resource_discovery import DiscoveryError


def recent(identifier='10001', title='虚构电影', **extra):
    return {'id': identifier, 'title': title,
            'pic': {'normal': 'https://img1.doubanio.com/view/photo/s_ratio_poster/public/example.jpg'},
            'uri': f'douban://douban.com/movie/{identifier}', **extra}


def legacy(identifier='20001', title='虚构剧集', **extra):
    return {'id': identifier, 'title': title, 'cover': 'https://img2.doubanio.com/example.jpg',
            'url': f'https://movie.douban.com/subject/{identifier}/', **extra}


class JsonResponse:
    def __init__(self, body=b'{}', *, status=200, headers=None):
        self.status = status
        self.headers = Message()
        for key, value in (headers or {'Content-Type': 'application/json; charset=utf-8'}).items():
            self.headers[key] = value
        self.body = io.BytesIO(body)

    def getheader(self, name, default=None):
        return self.headers.get(name, default)

    def read1(self, size):
        return self.body.read(size)


class DripSocket:
    """Memory socket that models repeated receives under inactivity timeout."""
    def __init__(self, prefix, drips, clock):
        self.prefix, self.drips, self.clock = prefix, io.BytesIO(drips), clock
        self.timeout = 100

    def settimeout(self, timeout):
        self.timeout = timeout

    def recv_into(self, buffer):
        if self.prefix:
            value, self.prefix = self.prefix, b''
        else:
            if self.timeout < .01:
                self.clock[0] += self.timeout
                raise TimeoutError
            self.clock[0] += .01
            value = self.drips.read(1)
        buffer[:len(value)] = value
        return len(value)

    def makefile(self, mode):
        class Raw(io.RawIOBase):
            def __init__(self, sock):
                self._sock = sock

            def readable(self):
                return True

            def readinto(self, buffer):
                return self._sock.recv_into(buffer)

        return io.BufferedReader(Raw(self))


class MemoryConnection:
    response_class = HTTPResponse

    def __init__(self, sock):
        self.sock, self.response = sock, None

    def connect(self):
        pass

    def request(self, *args, **kwargs):
        pass

    def getresponse(self):
        self.response = self.response_class(self.sock, method='GET')
        self.response.begin()
        return self.response

    def close(self):
        if self.response:
            self.response.close()


class HotTitlesTests(unittest.TestCase):
    def test_recent_movie_and_tv_keep_independent_ranks_and_stable_ids(self):
        with patch.object(hot_titles, '_fetch_json', side_effect=[
                {'items': [recent(), recent('10002', '第二部虚构电影')]},
                {'items': [recent('10001', '同编号虚构剧集')]}]) as fetch:
            result = hot_titles.fetch_hot(['movie', 'tv'], limit=2)
        self.assertEqual([item['provider_key'] for item in result['items']],
                         ['douban:movie/10001', 'douban:movie/10002', 'douban:tv/10001'])
        self.assertEqual([item['rank'] for item in result['items']], [1, 2, 1])
        self.assertEqual(result['items'][0]['provider_url'], 'https://movie.douban.com/subject/10001/')
        self.assertEqual([entry['status'] for entry in result['providers']], ['available', 'available'])
        self.assertTrue(all(entry['source'] == 'douban_recent_hot' for entry in result['providers']))
        self.assertIn('limit=2', fetch.call_args_list[0].args[0])
        self.assertIn('type=tv', fetch.call_args_list[1].args[0])

    def test_title_changes_do_not_change_provider_key(self):
        with patch.object(hot_titles, '_fetch_json', side_effect=[
                {'items': [recent(title='原来的虚构片名')]}, {'items': [recent(title='新的虚构片名')]}]):
            before = hot_titles.fetch_hot(['movie'])['items'][0]
            after = hot_titles.fetch_hot(['movie'])['items'][0]
        self.assertEqual(before['provider_key'], after['provider_key'])
        self.assertNotEqual(before['title'], after['title'])

    def test_legacy_fallback_is_explicit_and_retains_primary_failure(self):
        with patch.object(hot_titles, '_fetch_json', side_effect=[
                DiscoveryError('热门接口暂不可用', code='unavailable'), {'subjects': [legacy()]}]) as fetch:
            result = hot_titles.fetch_hot(['tv'], limit=3)
        provider = result['providers'][0]
        self.assertEqual(result['items'][0]['provider_key'], 'douban:tv/20001')
        self.assertEqual(provider['status'], 'available')
        self.assertEqual(provider['source'], 'douban_search_subjects')
        self.assertTrue(provider['fallback'])
        self.assertEqual(provider['primary_error_code'], 'unavailable')
        self.assertIn('/j/search_subjects?', fetch.call_args.args[0])
        self.assertIn('tag=%E7%83%AD%E9%97%A8', fetch.call_args.args[0])
        self.assertIn('page_limit=3', fetch.call_args.args[0])

    def test_one_kind_failure_preserves_other_kind_and_never_invents_titles(self):
        with patch.object(hot_titles, '_fetch_json', side_effect=[
                {'items': [recent()]}, DiscoveryError('拒绝访问', code='blocked'),
                DiscoveryError('网络不可用', code='unavailable')]):
            result = hot_titles.fetch_hot(['movie', 'tv'])
        self.assertEqual([item['title'] for item in result['items']], ['虚构电影'])
        self.assertEqual(result['providers'][1]['status'], 'unavailable')
        self.assertEqual(result['providers'][1]['error_code'], 'unavailable')
        self.assertEqual(result['providers'][1]['primary_error_code'], 'blocked')

    def test_empty_or_malformed_lists_fall_back_without_mock_data(self):
        for payload in ({'items': []}, {'items': 'bad'}, [], {'unexpected': []}):
            with self.subTest(payload=payload), patch.object(hot_titles, '_fetch_json',
                    side_effect=[payload, {'subjects': []}]):
                result = hot_titles.fetch_hot(['movie'])
            self.assertEqual(result['items'], [])
            self.assertEqual(result['providers'][0]['status'], 'unavailable')
            self.assertEqual(result['providers'][0]['error_code'], 'empty')

    def test_invalid_items_are_skipped_and_rank_is_not_renumbered(self):
        items = [None, recent(identifier='../oops'), recent(title='  '),
                 recent('10002', '  有效的虚构片名\n '), recent('10002', '重复'),
                 recent('10003', '另一个有效片名')]
        with patch.object(hot_titles, '_fetch_json', return_value={'items': items}):
            result = hot_titles.fetch_hot(['movie'], limit=5)
        self.assertEqual([item['rank'] for item in result['items']], [4, 6])
        self.assertEqual(result['items'][0]['title'], '有效的虚构片名')
        self.assertEqual(len({item['provider_key'] for item in result['items']}), 2)

    def test_untrusted_links_are_removed_and_subject_url_is_canonical(self):
        item = recent(uri='javascript:alert(1)', url='https://attacker.test/redirect',
                      pic={'normal': 'http://127.0.0.1/private'}, year='2026')
        with patch.object(hot_titles, '_fetch_json', return_value={'items': [item]}):
            actual = hot_titles.fetch_hot(['movie'])['items'][0]
        self.assertEqual(actual['provider_url'], 'https://movie.douban.com/subject/10001/')
        self.assertEqual(actual['poster_url'], '')
        self.assertEqual(actual['year'], '2026')

    def test_poster_uses_safe_large_image_when_normal_is_missing(self):
        item = recent(pic={'large': 'https://img3.doubanio.com/large.jpg'})
        with patch.object(hot_titles, '_fetch_json', return_value={'items': [item]}):
            actual = hot_titles.fetch_hot(['movie'])['items'][0]
        self.assertEqual(actual['poster_url'], 'https://img3.doubanio.com/large.jpg')

    def test_kinds_and_limit_are_validated_before_network_access(self):
        for kinds, limit in [(['anime'], 1), (['movie'], 0), (['tv'], 101), (['tv'], True),
                             ('movie', 2), ([], 1), (['tv'], '2')]:
            with self.subTest(kinds=kinds, limit=limit), patch.object(hot_titles, '_fetch_json') as fetch:
                with self.assertRaises(ValueError):
                    hot_titles.fetch_hot(kinds, limit=limit)
                fetch.assert_not_called()

    def test_repeated_kinds_and_excess_results_are_bounded(self):
        with patch.object(hot_titles, '_fetch_json', return_value={'items': [recent('1'), recent('2')]}) as fetch:
            result = hot_titles.fetch_hot(['movie', 'movie'], limit=1)
        self.assertEqual(len(result['items']), 1)
        self.assertEqual(len(result['providers']), 1)
        fetch.assert_called_once()


class HotTransportTests(unittest.TestCase):
    URL = 'https://m.douban.com/rexxar/api/v2/subject/recent_hot/movie?start=0&limit=2'

    def fetch_response(self, response):
        with patch.object(hot_titles, '_addresses', return_value=['1.1.1.1']), \
                patch.object(hot_titles, '_PinnedHTTPSConnection') as factory:
            factory.return_value.getresponse.return_value = response
            value = hot_titles._fetch_json(self.URL)
        return value, factory

    def test_json_transport_pins_public_address_without_credentials(self):
        payload = {'items': [recent()]}
        value, factory = self.fetch_response(JsonResponse(json.dumps(payload).encode()))
        self.assertEqual(value, payload)
        self.assertEqual(factory.call_args.args[:2], ('m.douban.com', ['1.1.1.1']))
        headers = factory.return_value.request.call_args.kwargs['headers']
        self.assertNotIn('Cookie', headers)
        self.assertNotIn('Authorization', headers)
        self.assertEqual(headers['Accept-Encoding'], 'identity')
        factory.return_value.close.assert_called_once()

    def test_only_fixed_public_https_hosts_can_be_fetched(self):
        for url in ('http://m.douban.com/path', 'https://attacker.test/',
                    'https://m.douban.com:444/', 'https://secret@m.douban.com/',
                    'https://m.douban.com\\@127.0.0.1/', 'https://127.0.0.1/'):
            with self.subTest(url=url), patch.object(hot_titles, '_addresses') as dns:
                with self.assertRaises(DiscoveryError):
                    hot_titles._fetch_json(url)
                dns.assert_not_called()

    def test_private_and_mixed_dns_are_blocked_before_connection(self):
        for addresses in (['127.0.0.1'], ['1.1.1.1', '192.168.1.2'], ['::1']):
            rows = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (ip, 443)) for ip in addresses]
            with self.subTest(addresses=addresses), patch('film_share.resource_discovery.socket.getaddrinfo', return_value=rows), \
                    patch.object(hot_titles, '_PinnedHTTPSConnection') as factory:
                with self.assertRaises(DiscoveryError) as caught:
                    hot_titles._fetch_json(self.URL)
                self.assertEqual(caught.exception.code, 'unsafe_url')
                factory.assert_not_called()

    def test_redirect_is_never_followed_even_to_an_allowed_host(self):
        for location in ('https://attacker.test/collect', 'https://movie.douban.com/j/search_subjects'):
            with self.subTest(location=location), self.assertRaises(DiscoveryError) as caught:
                self.fetch_response(JsonResponse(status=302, headers={'Location': location}))
            self.assertEqual(caught.exception.code, 'redirect')

    def test_body_limit_applies_with_and_without_content_length(self):
        for index, headers in enumerate((
                {'Content-Type': 'application/json', 'Content-Length': str(hot_titles.MAX_BYTES + 1)},
                {'Content-Type': 'application/json', 'Content-Length': '9' * 5000},
                {'Content-Type': 'application/json'})):
            with self.subTest(case=index), self.assertRaises(DiscoveryError) as caught:
                self.fetch_response(JsonResponse(b' ' * (hot_titles.MAX_BYTES + 1), headers=headers))
            self.assertEqual(caught.exception.code, 'too_large')

    def test_invalid_json_compression_html_and_truncation_are_explicit_failures(self):
        cases = [
            (JsonResponse(b'not json'), 'invalid_response'),
            (JsonResponse(b'\xff'), 'invalid_response'),
            (JsonResponse(b'{}', headers={'Content-Type': 'text/html'}), 'content_type'),
            (JsonResponse(b'{}', headers={'Content-Type': 'application/json', 'Content-Encoding': 'gzip'}), 'encoding'),
            (JsonResponse(b'{}', headers={'Content-Type': 'application/json', 'Content-Length': '20'}), 'unavailable'),
            (JsonResponse(status=429), 'blocked'), (JsonResponse(status=503), 'http_error'),
        ]
        for response, code in cases:
            with self.subTest(code=code), self.assertRaises(DiscoveryError) as caught:
                self.fetch_response(response)
            self.assertEqual(caught.exception.code, code)

    def test_connection_failure_is_bounded_and_does_not_leak_error_details(self):
        with patch.object(hot_titles, '_addresses', return_value=['1.1.1.1']), \
                patch.object(hot_titles, '_PinnedHTTPSConnection') as factory:
            factory.return_value.request.side_effect = TimeoutError('private deployment details')
            with self.assertRaises(DiscoveryError) as caught:
                hot_titles._fetch_json(self.URL)
        self.assertEqual(caught.exception.code, 'unavailable')
        self.assertNotIn('private', str(caught.exception))
        self.assertEqual(factory.call_count, 1)
        factory.return_value.close.assert_called_once()

    def test_body_read_stops_when_total_deadline_is_exhausted(self):
        clock = [0.0]

        class ExpiringResponse(JsonResponse):
            def read1(self, size):
                clock[0] = 99.0
                return super().read1(size)

        with patch.object(hot_titles.time, 'monotonic', side_effect=lambda: clock[0]), \
                self.assertRaises(DiscoveryError) as caught:
            self.fetch_response(ExpiringResponse(b'{"items":[]}'))
        self.assertEqual(caught.exception.code, 'unavailable')

    def test_absolute_deadline_applies_inside_response_headers_and_chunk_framing(self):
        headers = (b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n'
                   b'Transfer-Encoding: chunked\r\n\r\n')
        body = b'0000000000000002\r\n{}\r\n0\r\n\r\n'
        for prefix, drips in ((b'', headers + body), (headers, body)):
            clock = [0.0]
            connection = MemoryConnection(DripSocket(prefix, drips, clock))
            with self.subTest(phase='headers' if not prefix else 'chunk'), \
                    patch.object(hot_titles, 'TOTAL_SECONDS', .03), \
                    patch.object(hot_titles.time, 'monotonic', side_effect=lambda: clock[0]), \
                    patch.object(hot_titles, '_addresses', return_value=['1.1.1.1']), \
                    patch.object(hot_titles, '_PinnedHTTPSConnection', return_value=connection):
                with self.assertRaises(DiscoveryError) as caught:
                    hot_titles._fetch_json(self.URL)
                self.assertEqual(caught.exception.code, 'unavailable')
                self.assertLessEqual(clock[0], .04)

    def test_deadline_response_still_parses_a_complete_json_response(self):
        clock = [0.0]
        wire = b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 2\r\n\r\n{}'
        connection = MemoryConnection(DripSocket(wire, b'', clock))
        with patch.object(hot_titles, '_addresses', return_value=['1.1.1.1']), \
                patch.object(hot_titles, '_PinnedHTTPSConnection', return_value=connection):
            self.assertEqual(hot_titles._fetch_json(self.URL), {})

    def test_unsupported_response_socket_layout_fails_closed(self):
        class UnsupportedSocket:
            def settimeout(self, timeout):
                pass

            def makefile(self, mode):
                return io.BytesIO(b'HTTP/1.1 200 OK\r\n\r\n{}')

        connection = MemoryConnection(UnsupportedSocket())
        with patch.object(hot_titles, '_addresses', return_value=['1.1.1.1']), \
                patch.object(hot_titles, '_PinnedHTTPSConnection', return_value=connection), \
                self.assertRaises(DiscoveryError) as caught:
            hot_titles._fetch_json(self.URL)
        self.assertEqual(caught.exception.code, 'unavailable')

    def test_dns_error_releases_the_slot_for_the_next_request(self):
        slot = threading.BoundedSemaphore(1)
        with patch.object(hot_titles, '_DNS_SLOT', slot), \
                patch.object(hot_titles, '_addresses', side_effect=[
                    DiscoveryError('无法解析', code='unavailable'), ['1.1.1.1']]) as resolve:
            with self.assertRaises(DiscoveryError):
                hot_titles._resolve_addresses('m.douban.com', time.monotonic() + 1)
            self.assertEqual(hot_titles._resolve_addresses('m.douban.com', time.monotonic() + 1), ['1.1.1.1'])
            self.assertEqual(resolve.call_count, 2)

    def test_dns_timeout_returns_with_one_resolver_slot_and_no_retry_backlog(self):
        release, finished = threading.Event(), threading.Event()

        def blocked_resolver(host):
            try:
                release.wait(.5)
                return ['1.1.1.1']
            finally:
                finished.set()

        started = time.monotonic()
        try:
            with patch.object(hot_titles, 'TOTAL_SECONDS', .03), \
                    patch.object(hot_titles, '_DNS_SLOT', threading.BoundedSemaphore(1), create=True), \
                    patch.object(hot_titles, '_addresses', side_effect=blocked_resolver) as resolve, \
                    patch.object(hot_titles, '_PinnedHTTPSConnection') as factory:
                for _ in range(2):
                    with self.assertRaises(DiscoveryError) as caught:
                        hot_titles._fetch_json(self.URL)
                    self.assertEqual(caught.exception.code, 'unavailable')
                self.assertEqual(resolve.call_count, 1)
                factory.assert_not_called()
                self.assertLess(time.monotonic() - started, .2)
        finally:
            release.set()
            finished.wait(.5)


if __name__ == '__main__':
    unittest.main()
