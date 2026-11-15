import socket
import io
import unittest
from email.message import Message
from http.client import HTTPResponse
from unittest.mock import patch

from film_share import resource_discovery as discovery


SOURCE = {'id': 'swangpan', 'name': '资源网站', 'url': 'https://www.swangpan.com/', 'enabled': True}
SEARCH = '''<html><head><title>搜索结果</title></head><body>
<nav><a href="/category/tv">电视剧</a></nav>
<article><img src="/posters/one.jpg"><h2 class="entry-title"><a href="/resource/one">示例剧 全24集</a></h2></article>
<article><h2><a href="https://www.swangpan.com/resource/two">第二部 连载中</a></h2></article>
<h2><a href="https://attacker.test/collect">外站</a></h2>
<h2><a href="javascript:alert(1)">脚本</a></h2></body></html>'''
DETAIL = '''<html><head><title>示例剧 - 网盘资源站</title>
<meta property="og:image" content="https://images.example.net/poster.jpg"></head>
<body><header>网站菜单</header><article><h1>示例剧</h1><div class="entry-content">
<p>连载中 共24集 更新至8集</p><img data-src="/poster.jpg">
<h2>百度网盘</h2><p><a href="https://pan.baidu.com/s/fictional?pwd=a1b2">百度下载</a></p>
<h3>夸克网盘</h3><p>https://pan.quark.cn/s/fictional?pwd=1234</p>
<script>window.location='https://evil.test'; 完结 全99集</script>
</div></article><footer>站点页脚</footer></body></html>'''


class DiscoveryTests(unittest.TestCase):
    def test_search_parses_article_titles_and_first_poster_without_external_links(self):
        with patch.object(discovery, '_fetch', return_value=('https://www.swangpan.com/?s=x', SEARCH)) as fetch:
            result = discovery.search(SOURCE, '示例 剧')
        self.assertEqual([item['url'] for item in result['items']], [
            'https://www.swangpan.com/resource/one', 'https://www.swangpan.com/resource/two'])
        self.assertEqual(result['items'][0]['title'], '示例剧 全24集')
        self.assertEqual(result['items'][0]['poster_url'], 'https://www.swangpan.com/posters/one.jpg')
        self.assertIn('s=%E7%A4%BA%E4%BE%8B+%E5%89%A7', fetch.call_args.args[0])
        self.assertFalse(result['blocked'])

    def test_search_prefers_article_heading_over_cover_image_alt(self):
        content = SEARCH.replace('<img src="/posters/one.jpg">',
            '<a href="/resource/one"><img src="/posters/one.jpg" alt="封面图片"></a>')
        with patch.object(discovery, '_fetch', return_value=(SOURCE['url'], content)):
            result = discovery.search(SOURCE, '示例剧')
        self.assertEqual(result['items'][0]['title'], '示例剧 全24集')
        self.assertEqual(len(result['items']), 2)

    def test_search_deduplicates_tracking_variants_and_supports_page_parameters(self):
        content = SEARCH.replace('</body>', '<article><h2><a href="/resource/one?utm_source=test">重复结果</a></h2></article></body>')
        source = {**SOURCE, 'search_param': 'q', 'page_param': 'p'}
        with patch.object(discovery, '_fetch', return_value=('https://www.swangpan.com/?q=示例&p=2', content)) as fetch:
            result = discovery.search(source, '示例剧', page=2)
        self.assertEqual(result['page'], 2)
        self.assertIsNone(result['next_page'])
        self.assertEqual(len(result['items']), 2)
        self.assertIn('q=%E7%A4%BA%E4%BE%8B%E5%89%A7', fetch.call_args.args[0])
        self.assertIn('p=2', fetch.call_args.args[0])
        self.assertEqual(result['items'][0]['source_name'], '资源网站')

    def test_rss_source_parses_candidates_and_cloud_links(self):
        feed = '''<?xml version="1.0"?><rss><channel><item>
          <title>示例剧 更新至8集</title><link>https://feed.example/resource/one</link>
          <description><![CDATA[连载中 https://pan.quark.cn/s/example?pwd=1234]]></description>
          <pubDate>Sat, 15 Nov 2026 01:00:00 GMT</pubDate>
        </item><item><title>其他作品</title><link>https://feed.example/resource/two</link><description>没有匹配</description></item></channel></rss>'''
        source = {'id': 'feed', 'name': 'RSS 来源', 'url': 'https://feed.example/feed.xml', 'kind': 'rss', 'enabled': True}
        with patch.object(discovery, '_fetch', return_value=(source['url'], feed)):
            result = discovery.search(source, '示例剧')
        self.assertEqual(len(result['items']), 1)
        item = result['items'][0]
        self.assertEqual(item['cloud_type'], 'quark')
        self.assertEqual(item['cloud_links'], ['https://pan.quark.cn/s/example?pwd=1234'])
        self.assertTrue(item['pub_date'])

    def test_probe_returns_safe_source_health_without_persisting_content(self):
        with patch.object(discovery, '_fetch', return_value=(SOURCE['url'], '<html><title>ok</title><body>ok</body></html>')):
            result = discovery.probe(SOURCE)
        self.assertEqual(result, {'source_id': 'swangpan', 'source_name': '资源网站',
                                  'status': 'available', 'url': SOURCE['url'], 'content_type': 'html'})

    def test_fetch_accepts_rss_content_type_for_rss_sources(self):
        response = PageResponse(200, body=b'<rss><channel><item><title>ok</title></item></channel></rss>',
                                headers={'Content-Type': 'application/rss+xml; charset=utf-8'})
        with patch.object(discovery, '_addresses', return_value=['1.1.1.1']), \
                patch.object(discovery, '_PinnedHTTPSConnection') as connection:
            connection.return_value.getresponse.return_value = response
            final, content = discovery._fetch(SOURCE['url'], {'www.swangpan.com'})
        self.assertEqual(final, SOURCE['url'])
        self.assertIn('<rss>', content)

    def test_probe_validates_rss_xml_instead_of_treating_it_as_html(self):
        source = {**SOURCE, 'id': 'feed', 'name': 'RSS 来源', 'kind': 'rss'}
        with patch.object(discovery, '_fetch', return_value=(source['url'], '<rss><channel /></rss>')):
            result = discovery.probe(source)
        self.assertEqual(result['content_type'], 'feed')

    def test_unknown_source_kind_fails_closed(self):
        with self.assertRaises(discovery.DiscoveryError) as caught:
            discovery.search({**SOURCE, 'kind': 'telegram'}, '示例剧')
        self.assertEqual(caught.exception.code, 'unsupported_source')

    def test_share_subfolder_fragment_is_preserved_in_candidate(self):
        result = discovery.parse_paste(SOURCE,
            '示例剧\n全24集\nhttps://pan.quark.cn/s/fictional#/list/share/folder-original')
        self.assertEqual(result['quark_url'], 'https://pan.quark.cn/s/fictional#/list/share/folder-original')

    def test_detail_extracts_evidence_both_drives_and_poster_without_guessing_folder(self):
        with patch.object(discovery, '_fetch', return_value=('https://www.swangpan.com/resource/one', DETAIL)):
            result = discovery.inspect(SOURCE, 'https://www.swangpan.com/resource/one')
        self.assertEqual(result['title'], '示例剧')
        self.assertEqual(result['analysis']['recommendation'], 'watch')
        self.assertEqual(result['analysis']['latest_episode'], 8)
        self.assertEqual(result['baidu_url'], 'https://pan.baidu.com/s/fictional?pwd=a1b2')
        self.assertEqual(result['quark_url'], 'https://pan.quark.cn/s/fictional?pwd=1234')
        self.assertEqual(result['poster_url'], 'https://images.example.net/poster.jpg')
        self.assertEqual(result['quark_folder'], '')
        self.assertEqual(result['baidu_folder'], '')
        self.assertNotIn('99', result['description'])
        self.assertNotIn('网站菜单', result['description'])

    def test_pasted_html_is_parsed_without_fetching_or_executing_scripts(self):
        with patch.object(discovery, '_fetch', side_effect=AssertionError('network forbidden')):
            result = discovery.parse_paste(SOURCE, DETAIL, 'https://www.swangpan.com/resource/one')
        self.assertEqual(result['title'], '示例剧')
        self.assertEqual(result['analysis']['latest_episode'], 8)
        self.assertFalse(result['submitted'])

    def test_plain_text_paste_preserves_evidence_and_direct_links(self):
        result = discovery.parse_paste(SOURCE,
            '示例剧\n全24集\n夸克：https://pan.quark.cn/s/fictional?pwd=1234')
        self.assertEqual(result['title'], '示例剧')
        self.assertEqual(result['analysis']['recommendation'], 'once')
        self.assertEqual(result['source_page'], '')
        self.assertEqual(result['quark_url'], 'https://pan.quark.cn/s/fictional?pwd=1234')

    def test_security_challenges_are_explicitly_blocked_without_fabricating_results(self):
        pages = ['<html><title>Just a moment...</title><script src="/cdn-cgi/challenge-platform/a"></script></html>',
                 '<html><title>安全验证</title><p>请完成验证后继续访问</p></html>',
                 '<html><title>Attention Required! | Cloudflare</title><p>Checking your browser</p></html>',
                 '<html><title>安全检查中...</title><p>系统正在设置安全验证，页面将自动刷新</p><script>document.cookie="cckey=example"</script></html>']
        for page in pages:
            with self.subTest(page=page), patch.object(discovery, '_fetch', return_value=(SOURCE['url'], page)):
                with self.assertRaises(discovery.DiscoveryError) as caught:
                    discovery.search(SOURCE, '示例剧')
                self.assertTrue(caught.exception.blocked)
                self.assertEqual(caught.exception.code, 'challenge')

    def test_external_and_unsafe_urls_are_rejected_before_fetch(self):
        with patch.object(discovery, '_fetch', side_effect=AssertionError('network forbidden')):
            for url in ('https://evil.test/resource/one', 'http://www.swangpan.com/a',
                        'https://user:secret@www.swangpan.com/a', 'https://www.swangpan.com:444/a',
                        'https://www.swangpan.com\\@127.0.0.1/a', 'https://www.swangpan.com/a\r\nX:1'):
                with self.subTest(url=url), self.assertRaises(discovery.DiscoveryError):
                    discovery.inspect(SOURCE, url)

    def test_disabled_source_is_never_contacted_and_paste_size_is_bounded(self):
        with patch.object(discovery, '_fetch', side_effect=AssertionError('network forbidden')):
            with self.assertRaises(discovery.DiscoveryError):
                discovery.search({**SOURCE, 'enabled': False}, '示例剧')
        with self.assertRaises(discovery.DiscoveryError) as caught:
            discovery.parse_paste(SOURCE, 'a' * (2 * 1024 * 1024 + 1))
        self.assertEqual(caught.exception.code, 'too_large')

    def test_public_host_with_private_or_mixed_dns_never_opens_a_connection(self):
        addresses = [('127.0.0.1',), ('10.0.0.1',), ('169.254.169.254',),
                     ('::1',), ('2606:4700:4700::1111', '192.168.0.1')]
        for values in addresses:
            rows = [(socket.AF_INET6 if ':' in value else socket.AF_INET, socket.SOCK_STREAM,
                     socket.IPPROTO_TCP, '', (value, 443)) for value in values]
            with self.subTest(values=values), patch.object(socket, 'getaddrinfo', return_value=rows), \
                    patch.object(discovery, '_PinnedHTTPSConnection', side_effect=AssertionError('connection forbidden')):
                with self.assertRaises(discovery.DiscoveryError) as caught:
                    discovery._fetch(SOURCE['url'], {'www.swangpan.com'})
                self.assertEqual(caught.exception.code, 'unsafe_url')

    def test_redirect_to_external_host_is_blocked_before_second_connection(self):
        response = PageResponse(302, headers={'Location': 'https://127.0.0.1/private'})
        with patch.object(discovery, '_addresses', return_value=['1.1.1.1']), \
                patch.object(discovery, '_PinnedHTTPSConnection') as connection:
            connection.return_value.getresponse.return_value = response
            with self.assertRaises(discovery.DiscoveryError) as caught:
                discovery._fetch(SOURCE['url'], {'www.swangpan.com'})
        self.assertEqual(caught.exception.code, 'unsafe_url')
        self.assertEqual(connection.call_count, 1)

    def test_changed_dns_on_same_host_redirect_cannot_connect_to_private_address(self):
        addresses = [[(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('1.1.1.1', 443))],
                     [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('127.0.0.1', 443))]]
        with patch.object(socket, 'getaddrinfo', side_effect=addresses), \
                patch.object(discovery, '_PinnedHTTPSConnection') as connection:
            connection.return_value.getresponse.return_value = PageResponse(302, headers={'Location': '/next'})
            with self.assertRaises(discovery.DiscoveryError) as caught:
                discovery._fetch(SOURCE['url'], {'www.swangpan.com'})
        self.assertEqual(caught.exception.code, 'unsafe_url')
        self.assertEqual(connection.call_count, 1)

    def test_fetch_limits_redirects_body_size_and_network_retries(self):
        cases = [(PageResponse(302, headers={'Location': '/next'}), 'redirect', 4),
                 (PageResponse(200, headers={'Content-Length': str(2 * 1024 * 1024 + 1)}), 'too_large', 1),
                 (PageResponse(200, body=b'x' * (2 * 1024 * 1024 + 1)), 'too_large', 1)]
        for response, code, count in cases:
            with self.subTest(code=code, count=count), \
                    patch.object(discovery, '_addresses', return_value=['1.1.1.1']), \
                    patch.object(discovery, '_PinnedHTTPSConnection') as connection:
                connection.return_value.getresponse.return_value = response
                with self.assertRaises(discovery.DiscoveryError) as caught:
                    discovery._fetch(SOURCE['url'], {'www.swangpan.com'})
                self.assertEqual(caught.exception.code, code)
                self.assertEqual(connection.call_count, count)
        with patch.object(discovery, '_addresses', return_value=['1.1.1.1']), \
                patch.object(discovery, '_PinnedHTTPSConnection') as connection:
            connection.return_value.request.side_effect = TimeoutError
            with self.assertRaises(discovery.DiscoveryError):
                discovery._fetch(SOURCE['url'], {'www.swangpan.com'})
            self.assertEqual(connection.call_count, 2)

    def test_pinned_connection_uses_public_ip_but_original_tls_hostname(self):
        connection = discovery._PinnedHTTPSConnection('www.swangpan.com', ['1.1.1.1'], 5)
        with patch.object(socket, 'create_connection') as connect:
            connection._context = context = unittest.mock.MagicMock()
            connection.connect()
        self.assertEqual(connect.call_args.args[0], ('1.1.1.1', 443))
        self.assertEqual(context.wrap_socket.call_args.kwargs['server_hostname'], 'www.swangpan.com')

    def test_truncated_http_response_is_retried_and_never_parsed_as_complete(self):
        class ResponseSocket:
            def makefile(self, _mode):
                return io.BytesIO(b'HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n'
                    b'Content-Length: 1000\r\n\r\n<html><h1>incomplete</h1></html>')
        responses = []
        for _ in range(2):
            response = HTTPResponse(ResponseSocket())
            response.begin()
            responses.append(response)
        with patch.object(discovery, '_addresses', return_value=['1.1.1.1']), \
                patch.object(discovery, '_PinnedHTTPSConnection') as connection:
            connection.return_value.getresponse.side_effect = responses
            with self.assertRaises(discovery.DiscoveryError):
                discovery._fetch(SOURCE['url'], {'www.swangpan.com'})
        self.assertEqual(connection.call_count, 2)

    def test_pinned_connection_stops_address_failover_when_deadline_passes(self):
        connection = discovery._PinnedHTTPSConnection('www.swangpan.com', ['1.1.1.1', '8.8.8.8'], 5)
        with patch.object(discovery.time, 'monotonic', side_effect=[0, 0, 6]), \
                patch.object(socket, 'create_connection', side_effect=TimeoutError) as connect:
            with self.assertRaises(TimeoutError):
                connection.connect()
        self.assertEqual(connect.call_count, 1)


class PageResponse:
    def __init__(self, status, body=b'', headers=None):
        self.status, self.body, self.offset = status, body, 0
        self.headers = Message()
        self.headers['Content-Type'] = 'text/html; charset=utf-8'
        for key, value in (headers or {}).items():
            self.headers[key] = value

    def getheader(self, name, default=None):
        return self.headers.get(name, default)

    def read1(self, size):
        result = self.body[self.offset:self.offset + size]
        self.offset += len(result)
        return result


if __name__ == '__main__':
    unittest.main()
