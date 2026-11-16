"""Read-only, bounded discovery from one configured public Telegram channel.

DOM selectors and message ordering follow CloudSaver's public Searcher.ts;
transport, URL boundaries and pagination state are local to Binding.
"""
import hashlib
import json
import re
import socket
import ssl
import threading
import time
from collections import OrderedDict
from html.parser import HTMLParser
from http.client import HTTPException, HTTPResponse, HTTPSConnection
from urllib.parse import parse_qs, urlencode, urlsplit

from .resource_discovery import (DiscoveryError, MAX_BYTES, MAX_SEARCH_ITEMS,
                                 MAX_SEARCH_PAGE, TIMEOUT, TOTAL_SECONDS,
                                 _addresses, _challenge, _cloud_links, _cloud_type,
                                 _decode, _fetch, _url)
from .resource_progress import analyze


MAX_CURSOR_SEARCHES = 64
MAX_CURSOR_PAGES = 100
CURSOR_TTL = 300
_CURSORS = OrderedDict()
_CURSOR_LOCK = threading.Lock()
_ERRORS = {
    'invalid_source': 'Telegram 来源配置或搜索参数不正确',
    'unconfigured': '请先配置 Telegram 公开频道地址',
    'auth_required': '该频道要求登录，请选择无需登录的公开频道',
    'channel_unavailable': '该公开频道或消息暂时无法读取',
    'timeout': 'Telegram 读取超时，请稍后重试',
    'network': 'Telegram 连接失败，请检查网络或代理配置',
    'challenge': 'Telegram 要求安全验证，自动读取已停止',
    'invalid_response': 'Telegram 返回内容或分页游标无效，请重新搜索',
    'unsafe_url': '只允许已配置 Telegram 公开频道及安全公开链接',
}
_CHANNEL = r'[A-Za-z][A-Za-z0-9_]{0,63}'
_RESERVED = {'s', 'c', 'joinchat', 'share', 'proxy', 'login', 'addstickers', 'addlist'}
_VOID = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr'}
_IGNORE = {'script', 'style', 'noscript', 'template', 'iframe'}


def _error(code):
    return DiscoveryError(_ERRORS[code], code=code,
                          blocked=code in {'invalid_source', 'unconfigured', 'auth_required',
                                           'challenge', 'unsafe_url'})


def _proxy(value):
    if not value:
        return None
    if (not isinstance(value, str) or len(value) > 2000 or '\\' in value
            or any(char.isspace() or ord(char) < 32 for char in value)):
        raise _error('invalid_source')
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or '').encode('idna').decode('ascii')
        port = parsed.port or 80
        if (parsed.scheme != 'http' or not host or parsed.username is not None
                or parsed.password is not None or parsed.path not in ('', '/')
                or parsed.query or parsed.fragment or not 1 <= port <= 65535
                or not re.fullmatch(r'[A-Za-z0-9.:-]+', host)):
            raise ValueError
        return host, port
    except (ValueError, UnicodeError):
        raise _error('invalid_source') from None


def _source(source):
    if (not isinstance(source, dict) or source.get('kind') != 'telegram'
            or source.get('enabled', True) is not True):
        raise _error('invalid_source')
    if not source.get('url'):
        raise _error('unconfigured')
    try:
        base = _url(source['url'], {'t.me'})
        parsed = urlsplit(base)
        match = re.fullmatch(r'/s/(' + _CHANNEL + r')/?', parsed.path)
        if not match or parsed.query or urlsplit(source['url']).fragment:
            raise ValueError
        channel = match[1].lower()
        if channel in _RESERVED:
            raise ValueError
    except (DiscoveryError, ValueError):
        raise _error('invalid_source') from None
    return 'https://t.me/s/' + channel, channel, _proxy(source.get('proxy_url'))


def _message_url(value, channel):
    try:
        value = _url(value, {'t.me'})
        parsed = urlsplit(value)
        match = re.fullmatch(r'/(?:s/)?(' + _CHANNEL + r')/([1-9][0-9]{0,15})/?', parsed.path)
        if not match or match[1].lower() != channel or parsed.query:
            raise ValueError
        return int(match[2]), 'https://t.me/s/' + channel + '/' + match[2]
    except (DiscoveryError, ValueError):
        raise _error('unsafe_url') from None


class _ProxyHTTPSConnection(HTTPSConnection):
    """HTTP CONNECT to a validated target IP, with TLS verification for t.me."""
    def __init__(self, host, addresses, proxy, timeout):
        super().__init__(proxy[0], port=proxy[1], timeout=timeout,
                         context=ssl.create_default_context())
        self.target_host, self.addresses = host, addresses

    def connect(self):
        deadline, last = time.monotonic() + self.timeout, None
        for address in self.addresses:
            raw = None
            try:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                raw = socket.create_connection((self.host, self.port), timeout=remaining)
                raw.settimeout(remaining)
                authority = f'[{address}]:443' if ':' in address else f'{address}:443'
                raw.sendall((f'CONNECT {authority} HTTP/1.1\r\nHost: {authority}\r\n\r\n').encode('ascii'))
                response = HTTPResponse(raw, method='CONNECT')
                try:
                    response.begin()
                    if response.status == 407:
                        raise _error('auth_required')
                    if response.status != 200:
                        raise OSError('Proxy CONNECT failed')
                finally:
                    response.close()
                self.sock = raw
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                self.sock.settimeout(remaining)
                self.sock = self._context.wrap_socket(self.sock, server_hostname=self.target_host)
                return
            except (OSError, HTTPException, DiscoveryError) as error:
                if raw is not None:
                    raw.close()
                if isinstance(error, DiscoveryError):
                    raise
                last = error
        raise last or OSError('No public target address')


def _fetch_proxy(url, proxy):
    # Explicit proxies may be local; only the configured public Telegram target
    # is tunneled. The proxy never resolves an unvalidated target hostname.
    parsed = urlsplit(_url(url, {'t.me'}))
    addresses = _addresses(parsed.hostname)
    deadline = time.monotonic() + TOTAL_SECONDS
    connection = _ProxyHTTPSConnection(parsed.hostname, addresses, proxy, TIMEOUT)
    try:
        connection.request('GET', parsed.path + ('?' + parsed.query if parsed.query else ''),
                           headers={'Host': parsed.hostname, 'User-Agent': 'BindingResourceReader/1.0',
                                    'Accept': 'text/html,application/xhtml+xml',
                                    'Accept-Encoding': 'identity', 'Connection': 'close'})
        response = connection.getresponse()
        if response.status in (401, 407):
            raise _error('auth_required')
        if response.status == 429:
            raise _error('challenge')
        if response.status != 200:
            raise _error('channel_unavailable')
        length = response.getheader('Content-Length')
        if length is not None and (not length.isdigit() or int(length) > MAX_BYTES):
            raise _error('invalid_response')
        if (response.getheader('Content-Encoding', 'identity').lower() not in ('', 'identity')
                or response.headers.get_content_type() not in ('text/html', 'application/xhtml+xml')):
            raise _error('invalid_response')
        chunks, size = [], 0
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            if connection.sock is not None:
                connection.sock.settimeout(min(TIMEOUT, remaining))
            chunk = response.read1(min(65536, MAX_BYTES + 1 - size))
            if not chunk:
                break
            size += len(chunk)
            if size > MAX_BYTES:
                raise _error('invalid_response')
            chunks.append(chunk)
        if length is not None and size != int(length):
            raise HTTPException('Incomplete response')
        return url, _decode(b''.join(chunks), response)
    finally:
        connection.close()


def _read(url, channel, proxy):
    try:
        final, content = _fetch_proxy(url, proxy) if proxy else _fetch(url, {'t.me'})
        parsed = urlsplit(_url(final, {'t.me'}))
        if not re.fullmatch(r'/s/' + re.escape(channel) + r'(?:/[1-9][0-9]{0,15})?/?', parsed.path, re.I):
            raise _error('channel_unavailable')
        return content
    except DiscoveryError as error:
        code = error.code if error.code in _ERRORS else ('network' if error.code == 'unavailable' else 'invalid_response')
        raise _error(code) from None
    except TimeoutError:
        raise _error('timeout') from None
    except (OSError, HTTPException):
        raise _error('network') from None


class _Node:
    def __init__(self, tag='', attrs=None):
        self.tag, self.attrs, self.children = tag, attrs or {}, []

    def has_class(self, name):
        return name in self.attrs.get('class', '').split()


def _walk(node):
    pending = [node]
    while pending:
        current = pending.pop()
        if isinstance(current, _Node):
            yield current
            if current.tag not in _IGNORE:
                pending.extend(reversed(current.children))


def _text(node):
    parts, pending = [], [node]
    while pending:
        current = pending.pop()
        if isinstance(current, str):
            parts.append(current)
        elif current.tag not in _IGNORE:
            if current.tag in {'br', 'p', 'div', 'blockquote'}:
                parts.append('\n')
            pending.extend(reversed(current.children))
    return '\n'.join(re.sub(r'[^\S\n]+', ' ', line).strip()
                     for line in ''.join(parts).splitlines() if line.strip())


class _Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _Node()
        self.stack, self.count = [self.root], 0

    def handle_starttag(self, tag, attrs):
        self.count += 1
        if self.count > 50000 or len(self.stack) >= 256:
            raise _error('invalid_response')
        node = _Node(tag, dict(attrs))
        self.stack[-1].children.append(node)
        if tag not in _VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in _VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                break

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def _safe_link(value):
    try:
        return _url(value, keep_fragment=True)
    except DiscoveryError:
        return ''


def _item(wrapper, channel):
    nodes = list(_walk(wrapper))
    post = next((node.attrs.get('data-post', '') for node in nodes
                 if node.has_class('tgme_widget_message')), '')
    match = re.fullmatch(re.escape(channel) + r'/([1-9][0-9]{0,15})', post, re.I)
    text_node = next((node for node in nodes if node.has_class('tgme_widget_message_text')
                      or node.has_class('js-message_text')), None)
    if not match or text_node is None:
        return None
    description = _text(text_node)[:20000]
    if not description:
        return None
    anchors = [node for node in _walk(text_node) if node.tag == 'a']
    safe = [_safe_link(node.attrs.get('href', '')) for node in anchors]
    links = list(dict.fromkeys(link for value in [description, *safe]
                              for candidate in _cloud_links(value)
                              for link in [_safe_link(candidate)] if link))[:20]
    # Anchor labels can omit the actual download URL. Keep validated links in
    # the plain-text evidence so local candidate prefill has the same evidence.
    for link in links:
        if link not in description:
            description += '\n' + link
    poster = ''
    for node in nodes:
        if node.has_class('tgme_widget_message_photo_wrap'):
            image = re.search(r'url\(\s*([\'\"]?)(.*?)\1\s*\)', node.attrs.get('style', ''), re.I)
            if image:
                poster = _safe_link(image[2])
                if poster:
                    break
    return {'title': description.splitlines()[0][:300],
            'url': 'https://t.me/' + channel + '/' + match[1], 'description': description[:20000],
            'poster_url': poster,
            'pub_date': next((node.attrs['datetime'][:100] for node in nodes
                              if node.tag == 'time' and node.attrs.get('datetime')), ''),
            'tags': list(dict.fromkeys(text[:100] for node in anchors
                                      for text in [_text(node)] if text.startswith('#')))[:30],
            'cloud_links': links, 'cloud_type': _cloud_type(links), '_id': int(match[1])}


def _parse(content, channel):
    if not isinstance(content, str) or len(content.encode('utf-8')) > MAX_BYTES or not content.strip():
        raise _error('invalid_response')
    _challenge(content)
    page = _Page()
    page.feed(content)
    page.close()
    nodes = list(_walk(page.root))
    errors = [node for node in nodes if node.has_class('tgme_page_error')]
    if errors:
        text = ' '.join(_text(node) for node in errors).casefold()
        raise _error('auth_required' if any(s in text for s in ('log in', 'login', 'sign in', '登录'))
                     else 'channel_unavailable')
    wrappers = [node for node in nodes if node.has_class('tgme_widget_message_wrap')]
    if not wrappers and not any(node.has_class('tgme_channel_history') for node in nodes):
        raise _error('invalid_response')
    unique = {}
    for wrapper in wrappers:
        item = _item(wrapper, channel)
        if item:
            unique.setdefault(item['_id'], item)
    items = sorted(unique.values(), key=lambda item: item['_id'], reverse=True)
    before = None
    for node in nodes:
        if not node.has_class('tme_messages_more'):
            continue
        value = node.attrs.get('data-before')
        href = node.attrs.get('href')
        if href:
            # Never turn a pagination link into a request target. Only accept a
            # cursor for the same public channel, then rebuild our own URL.
            target = urlsplit(href)
            if ((target.scheme and target.scheme != 'https') or target.netloc not in ('', 't.me')
                    or target.path.lower().rstrip('/') != '/s/' + channel):
                raise _error('invalid_response')
            values = parse_qs(target.query).get('before', [])
            if value is None and len(values) == 1:
                value = values[0]
        if value is None:
            continue
        if not re.fullmatch(r'[1-9][0-9]{0,15}', value):
            raise _error('invalid_response')
        cursor = int(value)
        if items and cursor > items[-1]['_id']:
            raise _error('invalid_response')
        before = min(before, cursor) if before is not None else cursor
    if len(items) > MAX_SEARCH_ITEMS:
        items = items[:MAX_SEARCH_ITEMS]
        before = items[-1]['_id']
    return items, before


def _cache_key(source, keyword):
    fingerprint = json.dumps(source, ensure_ascii=True, sort_keys=True, default=str)
    return hashlib.sha256(fingerprint.encode()).hexdigest(), keyword


def _prune(now):
    for key, entry in list(_CURSORS.items()):
        if now - entry['created'] >= CURSOR_TTL:
            del _CURSORS[key]
    while len(_CURSORS) > MAX_CURSOR_SEARCHES:
        _CURSORS.popitem(last=False)


def search(source, keyword, *, page=1):
    base, channel, proxy = _source(source)
    if (not isinstance(keyword, str) or not keyword.strip() or len(keyword) > 200
            or type(page) is not int or not 1 <= page <= MAX_SEARCH_PAGE):
        raise _error('invalid_source')
    keyword, cursor, entry = keyword.strip(), None, None
    key = _cache_key(source, keyword)
    with _CURSOR_LOCK:
        _prune(time.monotonic())
        if page > 1:
            entry = _CURSORS.get(key)
            if entry is None or page not in entry['pages']:
                raise _error('invalid_response')
            cursor = entry['pages'][page]
            _CURSORS.move_to_end(key)
    query = {'q': keyword}
    if cursor is not None:
        query['before'] = str(cursor)
    items, before = _parse(_read(base + '?' + urlencode(query), channel, proxy), channel)
    if cursor is not None and (any(item['_id'] >= cursor for item in items)
                               or before is not None and before >= cursor):
        raise _error('invalid_response')
    has_more = before is not None and page < min(MAX_SEARCH_PAGE, MAX_CURSOR_PAGES)
    with _CURSOR_LOCK:
        _prune(time.monotonic())
        if page == 1:
            entry = {'created': time.monotonic(), 'pages': {}}
            _CURSORS[key] = entry
        if _CURSORS.get(key) is entry and has_more:
            entry['pages'][page + 1] = before
        _prune(time.monotonic())
    for item in items:
        item.pop('_id')
        item.update(source_id=source.get('id', ''), source_name=source.get('name', ''))
    return {'source_id': source.get('id', ''), 'source_name': source.get('name', ''),
            'keyword': keyword, 'page': page, 'items': items, 'has_more': has_more,
            'next_page': page + 1 if has_more else None, 'blocked': False}


def probe(source):
    base, channel, proxy = _source(source)
    _parse(_read(base, channel, proxy), channel)
    return {'source_id': source.get('id', ''), 'source_name': source.get('name', ''),
            'status': 'available', 'url': base, 'content_type': 'telegram'}


def inspect(source, url):
    _, channel, proxy = _source(source)
    number, target = _message_url(url, channel)
    items, _ = _parse(_read(target, channel, proxy), channel)
    item = next((item for item in items if item['_id'] == number), None)
    if item is None:
        raise _error('channel_unavailable')
    shares = {'baidu': '', 'quark': ''}
    for link in item['cloud_links']:
        parsed = urlsplit(link)
        drive = {'pan.baidu.com': 'baidu', 'pan.quark.cn': 'quark'}.get(parsed.hostname)
        if drive and parsed.path.startswith('/s/') and parsed.path[3:] and not shares[drive]:
            shares[drive] = link
    return {'source_id': source.get('id', ''), 'source_page': item['url'], 'title': item['title'][:200],
            'year': None, 'season': None, 'description': item['description'],
            'poster_url': item['poster_url'], 'baidu_url': shares['baidu'], 'quark_url': shares['quark'],
            'baidu_folder': '', 'quark_folder': '', 'analysis': analyze(item['description']),
            'truncated': False, 'submitted': False, 'completion_verified': False}
