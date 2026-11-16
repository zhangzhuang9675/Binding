import io
import socket
import unittest
from email.message import Message
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

from film_share import telegram_discovery as telegram
from film_share.resource_discovery import DiscoveryError


SOURCE = {'id': 'public-channel', 'name': '公开频道', 'kind': 'telegram',
          'url': 'https://t.me/s/fictional_channel', 'enabled': True}


def message(number, text, *, channel='fictional_channel', image=''):
    return f'''<div class="tgme_widget_message_wrap js-widget_message_wrap">
      <div class="tgme_widget_message" data-post="{channel}/{number}">
      <a class="tgme_widget_message_photo_wrap" style="background-image:url('{image}')"></a>
      <div class="tgme_widget_message_text js-message_text">{text}</div>
      <a href="https://t.me/{channel}/{number}"><time datetime="2026-11-16T01:02:03+00:00">time</time></a>
      </div></div>'''


def history(*messages, before=None):
    more = f'<a class="tme_messages_more js-messages_more" data-before="{before}"></a>' if before else ''
    return '<html><body><section class="tgme_channel_history">' + more + ''.join(messages) + '</section></body></html>'


FIRST = history(message(120, '<b>示例剧 <i>第一季</i></b><br>连载中 共24集 更新至8集<br>'
    '<a href="https://pan.quark.cn/s/fictional?pwd=1234#/list/share/folder">夸克下载</a>'
    '<a href="?q=%23%E5%89%A7%E9%9B%86">#剧集</a>', image='https://images.example.net/poster.jpg'),
    message(125, '<strong>第二部</strong><br>https://pan.baidu.com/s/fictional?pwd=a1b2'), before=120)
SECOND = history(message(100, '更早资源<br>全10集'), before=100)


class TelegramTests(unittest.TestCase):
    def setUp(self):
        telegram._CURSORS.clear()

    def fetch(self, content=FIRST):
        return patch.object(telegram, '_fetch', side_effect=lambda url, hosts: (url, content))

    def test_search_parses_nested_text_links_tags_image_and_datetime_newest_first(self):
        with self.fetch() as fetch:
            result = telegram.search(SOURCE, ' 示例 剧 ')
        self.assertEqual([i['url'] for i in result['items']],
                         ['https://t.me/fictional_channel/125', 'https://t.me/fictional_channel/120'])
        item = result['items'][1]
        self.assertEqual(item['title'], '示例剧 第一季')
        self.assertIn('连载中 共24集 更新至8集', item['description'])
        self.assertEqual(item['poster_url'], 'https://images.example.net/poster.jpg')
        self.assertEqual(item['pub_date'], '2026-11-16T01:02:03+00:00')
        self.assertEqual(item['tags'], ['#剧集'])
        self.assertEqual(item['cloud_links'], ['https://pan.quark.cn/s/fictional?pwd=1234#/list/share/folder'])
        self.assertEqual(item['cloud_type'], 'quark')
        self.assertEqual(parse_qs(urlsplit(fetch.call_args.args[0]).query), {'q': ['示例 剧']})
        self.assertTrue(result['has_more'])
        self.assertEqual(result['next_page'], 2)

    def test_page_two_uses_previous_before_cursor_and_terminal_page_has_no_next(self):
        with patch.object(telegram, '_fetch', side_effect=lambda url, hosts:
                          (url, FIRST if 'before=' not in url else history(message(101, '较早资源')))) as fetch:
            telegram.search(SOURCE, '示例')
            second = telegram.search(SOURCE, '示例', page=2)
        self.assertEqual(parse_qs(urlsplit(fetch.call_args.args[0]).query), {'q': ['示例'], 'before': ['120']})
        self.assertEqual(second['items'][0]['title'], '较早资源')
        self.assertEqual(second['page'], 2)
        self.assertFalse(second['has_more'])
        self.assertIsNone(second['next_page'])

    def test_missing_expired_or_changed_config_cursor_does_not_repeat_first_page(self):
        with self.fetch():
            telegram.search(SOURCE, '示例')
        variants = [(SOURCE, '其他'), ({**SOURCE, 'proxy_url': 'http://127.0.0.1:3128'}, '示例'),
                    ({**SOURCE, '_config_version': 'changed'}, '示例')]
        for source, keyword in variants:
            with self.subTest(source=source, keyword=keyword), self.fetch() as fetch:
                with self.assertRaises(DiscoveryError) as caught:
                    telegram.search(source, keyword, page=2)
                self.assertEqual(caught.exception.code, 'invalid_response')
                fetch.assert_not_called()
        with patch.object(telegram.time, 'monotonic', return_value=10**12), self.fetch() as fetch:
            with self.assertRaises(DiscoveryError):
                telegram.search(SOURCE, '示例', page=2)
            fetch.assert_not_called()

    def test_cursor_cache_evicts_old_searches_and_refresh_clears_later_pages(self):
        with self.fetch():
            for index in range(telegram.MAX_CURSOR_SEARCHES + 1):
                telegram.search(SOURCE, str(index))
            with self.assertRaises(DiscoveryError):
                telegram.search(SOURCE, '0', page=2)
            telegram.search(SOURCE, 'new')
        with self.fetch(SECOND):
            telegram.search(SOURCE, 'new', page=2)
        with self.fetch(history()):
            telegram.search(SOURCE, 'new')
            with self.assertRaises(DiscoveryError):
                telegram.search(SOURCE, 'new', page=3)

    def test_foreign_posts_duplicates_scripts_and_unsafe_share_and_image_are_excluded(self):
        content = history(message(120, '安全标题<br><script>完结 全99集</script>'
            '<a href="https://user:secret@pan.quark.cn/s/stolen">凭据链接</a>'
            '<a href="https://pan.quark.cn/s/ok">合法链接</a>'
            '<a href="javascript:alert(1)">脚本链接</a>', image='https://127.0.0.1/private'),
            message(120, '重复资源'), message(999, '其他频道', channel='another_channel'))
        with self.fetch(content):
            result = telegram.search(SOURCE, '安全')
        self.assertEqual(len(result['items']), 1)
        item = result['items'][0]
        self.assertNotIn('99', item['description'])
        self.assertNotIn('secret', str(item))
        self.assertEqual(item['cloud_links'], ['https://pan.quark.cn/s/ok'])
        self.assertEqual(item['poster_url'], '')

    def test_inspect_selects_exact_message_and_uses_existing_detail_contract(self):
        with self.fetch():
            result = telegram.inspect(SOURCE, 'https://t.me/fictional_channel/120')
        self.assertEqual(result['source_page'], 'https://t.me/fictional_channel/120')
        self.assertEqual(result['title'], '示例剧 第一季')
        self.assertEqual(result['quark_url'], 'https://pan.quark.cn/s/fictional?pwd=1234#/list/share/folder')
        self.assertEqual(result['baidu_url'], '')
        self.assertEqual(result['analysis']['latest_episode'], 8)
        self.assertEqual(result['analysis']['recommendation'], 'watch')
        self.assertFalse(result['submitted'])
        self.assertFalse(result['completion_verified'])
        self.assertEqual(result['quark_folder'], '')

    def test_inspect_accepts_preview_message_url_and_rejects_missing_message(self):
        with self.fetch() as fetch:
            result = telegram.inspect(SOURCE, 'https://t.me/s/fictional_channel/125')
        self.assertEqual(result['title'], '第二部')
        self.assertEqual(fetch.call_args.args[0], 'https://t.me/s/fictional_channel/125')
        with self.fetch(), self.assertRaises(DiscoveryError) as caught:
            telegram.inspect(SOURCE, 'https://t.me/fictional_channel/999')
        self.assertEqual(caught.exception.code, 'channel_unavailable')

    def test_invalid_source_and_other_channel_inspect_fail_before_network(self):
        invalid = ['', 'https://t.me/fictional_channel', 'https://t.me/+private',
                   'https://t.me/s/joinchat', 'https://t.me/s/fictional_channel?before=4',
                   'https://t.me/s/fictional_channel/12', 'http://t.me/s/fictional_channel',
                   'https://user:secret@t.me/s/fictional_channel']
        with self.fetch() as fetch:
            for value in invalid:
                with self.subTest(value=value), self.assertRaises(DiscoveryError):
                    telegram.search({**SOURCE, 'url': value}, 'example')
            for value in ('https://t.me/other_channel/120', 'https://t.me/c/123/120',
                          'https://t.me/+private', 'https://evil.test/fictional_channel/120',
                          'https://t.me/s/fictional_channel/120?before=1',
                          'https://t.me/s/fictional_channel/%31%32%30'):
                with self.subTest(value=value), self.assertRaises(DiscoveryError):
                    telegram.inspect(SOURCE, value)
            for field in ({'enabled': False}, {'kind': 'html'}):
                with self.assertRaises(DiscoveryError):
                    telegram.probe({**SOURCE, **field})
            fetch.assert_not_called()

    def test_probe_accepts_valid_empty_channel_but_rejects_generic_or_login_pages(self):
        with self.fetch(history()):
            result = telegram.probe(SOURCE)
        self.assertEqual(result, {'source_id': 'public-channel', 'source_name': '公开频道',
            'status': 'available', 'url': SOURCE['url'], 'content_type': 'telegram'})
        cases = [('<html><p>not telegram</p></html>', 'invalid_response'),
                 ('<div class="tgme_page_error">This channel is private</div>', 'channel_unavailable'),
                 ('<div class="tgme_page_error">Please log in to view this channel</div>', 'auth_required'),
                 ('<title>Just a moment...</title>', 'challenge')]
        for body, code in cases:
            with self.subTest(code=code), self.fetch(body), self.assertRaises(DiscoveryError) as caught:
                telegram.probe(SOURCE)
            self.assertEqual(caught.exception.code, code)

    def test_non_decreasing_or_foreign_cursor_is_rejected(self):
        for more in ('<a class="tme_messages_more" data-before="125"></a>',
                     '<a class="tme_messages_more" href="https://t.me/s/other_channel?before=120"></a>'):
            content = history(message(120, '示例')) .replace('</section>', more + '</section>')
            with self.subTest(more=more), self.fetch(content), self.assertRaises(DiscoveryError) as caught:
                telegram.search(SOURCE, '示例')
            self.assertEqual(caught.exception.code, 'invalid_response')

    def test_invalid_inputs_and_network_errors_have_fixed_safe_codes(self):
        with self.fetch() as fetch:
            for keyword, page in [('', 1), ('a' * 201, 1), ('a', 0), ('a', True), ('a', 1001)]:
                with self.assertRaises(DiscoveryError):
                    telegram.search(SOURCE, keyword, page=page)
            fetch.assert_not_called()
        for error, code in [(TimeoutError('private details'), 'timeout'),
                            (OSError('private details'), 'network'),
                            (DiscoveryError('private details', code='too_large'), 'invalid_response')]:
            with self.subTest(code=code), patch.object(telegram, '_fetch', side_effect=error):
                with self.assertRaises(DiscoveryError) as caught:
                    telegram.search(SOURCE, '示例')
            self.assertEqual(caught.exception.code, code)
            self.assertNotIn('private details', str(caught.exception))

    def test_proxy_rejects_credentials_socks_or_extra_path_before_io(self):
        with self.fetch() as fetch, patch.object(socket, 'create_connection') as connect:
            for proxy in ('http://user:secret@localhost:3128', 'socks5://localhost:1080',
                          'http://localhost:3128/path', 'http://localhost:3128?token=secret'):
                with self.subTest(proxy=proxy), self.assertRaises(DiscoveryError):
                    telegram.search({**SOURCE, 'proxy_url': proxy}, '示例')
            fetch.assert_not_called()
            connect.assert_not_called()

    def test_proxy_fetch_validates_public_target_before_opening_proxy(self):
        with patch.object(telegram, '_addresses', side_effect=DiscoveryError('blocked', code='unsafe_url')), \
                patch.object(telegram, '_ProxyHTTPSConnection') as connect:
            with self.assertRaises(DiscoveryError) as caught:
                telegram.search({**SOURCE, 'proxy_url': 'http://127.0.0.1:3128'}, '示例')
        self.assertEqual(caught.exception.code, 'unsafe_url')
        connect.assert_not_called()

    def test_proxy_fetch_is_bounded_and_never_follows_redirects(self):
        cases = [(Response(302, headers={'Location': 'http://127.0.0.1/private'}), 'channel_unavailable'),
                 (Response(200, headers={'Content-Length': str(2 * 1024 * 1024 + 1)}), 'invalid_response'),
                 (Response(200, body=b'x' * (2 * 1024 * 1024 + 1)), 'invalid_response'),
                 (Response(200, headers={'Content-Encoding': 'gzip'}), 'invalid_response'),
                 (Response(401), 'auth_required'), (Response(404), 'channel_unavailable'),
                 (Response(200, body=b'bad', headers={'Content-Length': '100'}), 'network')]
        for response, code in cases:
            with self.subTest(code=code), patch.object(telegram, '_addresses', return_value=['1.1.1.1']), \
                    patch.object(telegram, '_ProxyHTTPSConnection') as connection:
                connection.return_value.getresponse.return_value = response
                with self.assertRaises(DiscoveryError) as caught:
                    telegram.search({**SOURCE, 'proxy_url': 'http://127.0.0.1:3128'}, '示例')
                self.assertEqual(caught.exception.code, code)
                self.assertEqual(connection.call_count, 1)

    def test_proxy_connect_tunnels_to_validated_ip_and_checks_original_tls_hostname(self):
        class ProxySocket:
            def __init__(self):
                self.sent = b''
            def makefile(self, mode, *args):
                return io.BytesIO(b'HTTP/1.1 200 Connection established\r\n\r\n')
            def sendall(self, data):
                self.sent += data
            def settimeout(self, timeout):
                pass
            def setsockopt(self, *args):
                pass
        raw = ProxySocket()
        connection = telegram._ProxyHTTPSConnection('t.me', ['1.1.1.1'], ('127.0.0.1', 3128), 5)
        connection._context = context = MagicMock()
        with patch.object(socket, 'create_connection', return_value=raw) as connect:
            connection.connect()
        self.assertEqual(connect.call_args.args[0], ('127.0.0.1', 3128))
        self.assertIn(b'CONNECT 1.1.1.1:443 ', raw.sent)
        self.assertEqual(context.wrap_socket.call_args.kwargs['server_hostname'], 't.me')

    def test_proxy_success_uses_configured_http_proxy_and_parses_channel(self):
        with patch.object(telegram, '_addresses', return_value=['1.1.1.1']), \
                patch.object(telegram, '_ProxyHTTPSConnection') as connection, \
                patch.object(telegram, '_fetch', side_effect=AssertionError('direct request forbidden')):
            connection.return_value.getresponse.return_value = Response(200, FIRST.encode())
            result = telegram.search({**SOURCE, 'proxy_url': 'http://127.0.0.1:3128'}, '示例')
        self.assertEqual(result['items'][0]['title'], '第二部')
        self.assertEqual(connection.call_args.args[:3], ('t.me', ['1.1.1.1'], ('127.0.0.1', 3128)))
        self.assertEqual(connection.return_value.request.call_args.kwargs['headers']['Host'], 't.me')
        connection.return_value.close.assert_called_once()

    def test_proxy_connect_formats_ipv6_authority_and_closes_rejected_tunnel(self):
        raw = MagicMock()
        raw.makefile.return_value = io.BytesIO(b'HTTP/1.1 407 Proxy authentication required\r\n\r\n')
        connection = telegram._ProxyHTTPSConnection('t.me', ['2606:4700:4700::1111'], ('127.0.0.1', 3128), 5)
        with patch.object(socket, 'create_connection', return_value=raw):
            with self.assertRaises(DiscoveryError) as caught:
                connection.connect()
        self.assertEqual(caught.exception.code, 'auth_required')
        self.assertIn(b'CONNECT [2606:4700:4700::1111]:443 ', raw.sendall.call_args.args[0])
        raw.close.assert_called_once()

    def test_more_link_cursor_is_rebuilt_and_a_repeated_page_cannot_advance(self):
        first = history(message(120, '示例')).replace('</section>',
            '<a class="tme_messages_more" href="/s/fictional_channel?before=120&q=untrusted"></a></section>')
        with self.fetch(first):
            result = telegram.search(SOURCE, '示例')
        self.assertTrue(result['has_more'])
        with self.fetch(first), self.assertRaises(DiscoveryError) as caught:
            telegram.search(SOURCE, '示例', page=2)
        self.assertEqual(caught.exception.code, 'invalid_response')

    def test_oversize_or_deeply_nested_html_fails_safely(self):
        for content in ('a' * (2 * 1024 * 1024 + 1), '<div>' * 300):
            with self.subTest(size=len(content)), self.fetch(content), self.assertRaises(DiscoveryError) as caught:
                telegram.probe(SOURCE)
            self.assertEqual(caught.exception.code, 'invalid_response')


class Response:
    def __init__(self, status, body=b'', headers=None):
        self.status, self.body, self.offset = status, body, 0
        self.headers = Message()
        self.headers['Content-Type'] = 'text/html; charset=utf-8'
        for key, value in (headers or {}).items():
            self.headers[key] = value

    def getheader(self, name, default=None):
        return self.headers.get(name, default)

    def read1(self, size):
        chunk = self.body[self.offset:self.offset + size]
        self.offset += len(chunk)
        return chunk


if __name__ == '__main__':
    unittest.main()
