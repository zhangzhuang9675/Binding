"""Bounded public webpage discovery. Reading a page never saves or transfers it."""
import ipaddress
import re
import socket
import ssl
import time
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from http.client import HTTPException, HTTPSConnection
from urllib.parse import parse_qsl, quote, urlencode, urljoin, urlsplit, urlunsplit

from .resource_progress import analyze


MAX_BYTES = 2 * 1024 * 1024
TIMEOUT = 10
TOTAL_SECONDS = 20
MAX_REDIRECTS = 3
MAX_SEARCH_ITEMS = 30
MAX_SEARCH_PAGE = 1000
SOURCE_KINDS = {'html', 'rss'}


class DiscoveryError(ValueError):
    def __init__(self, message, *, code='unavailable', blocked=False):
        super().__init__(message)
        self.code, self.blocked = code, blocked


def _url(value, hosts=None, *, keep_fragment=False):
    if (not isinstance(value, str) or not value or len(value) > 4000 or '\\' in value
            or any(char.isspace() or ord(char) < 32 for char in value)):
        raise DiscoveryError('来源地址格式不正确', code='unsafe_url', blocked=True)
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or '').encode('idna').decode('ascii').lower()
        invalid = (parsed.scheme != 'https' or not host or parsed.username or parsed.password
                   or parsed.port not in (None, 443) or not re.fullmatch(r'[a-z0-9.:-]+', host)
                   or host.endswith(('.local', '.localhost', '.internal')) or host == 'localhost')
        try:
            invalid = invalid or not ipaddress.ip_address(host).is_global
        except ValueError:
            invalid = invalid or '.' not in host
        if invalid or (hosts is not None and host not in hosts):
            raise ValueError
        return urlunsplit(('https', parsed.netloc, parsed.path or '/', parsed.query,
                           parsed.fragment if keep_fragment else ''))
    except (ValueError, UnicodeError):
        raise DiscoveryError('只允许已配置来源的公开 HTTPS 页面', code='unsafe_url', blocked=True) from None


def _source(source):
    if not isinstance(source, dict) or source.get('enabled', True) is not True:
        raise DiscoveryError('请选择已启用的资源来源', code='disabled', blocked=True)
    base = _url(source.get('url'))
    host = urlsplit(base).hostname.lower()
    hosts = {host}
    if host.startswith('www.'):
        hosts.add(host[4:])
    elif host.count('.') == 1 and not host.replace('.', '').isdigit():
        hosts.add('www.' + host)
    return base, hosts


def source_kind(source):
    """Return a deliberately small, safe source adapter name.

    Existing source settings predate adapters and therefore default to the
    HTML reader.  Unknown kinds fail closed instead of being treated as HTML.
    """
    kind = source.get('kind', 'html') if isinstance(source, dict) else ''
    if not isinstance(kind, str) or kind not in SOURCE_KINDS:
        raise DiscoveryError('该资源来源类型暂不支持', code='unsupported_source', blocked=True)
    return kind


def source_hosts(source):
    """Use the same canonical hostname aliases for discovery and persistence."""
    return _source(source)[1]


def _addresses(host):
    try:
        rows = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        addresses = list(dict.fromkeys(row[4][0] for row in rows))
        public = bool(addresses) and all(ipaddress.ip_address(address).is_global for address in addresses)
    except (OSError, ValueError):
        raise DiscoveryError('来源域名无法解析，请稍后重试') from None
    if not public:
        raise DiscoveryError('来源域名指向内网或保留地址，已阻止请求', code='unsafe_url', blocked=True)
    return addresses[:8]


class _PinnedHTTPSConnection(HTTPSConnection):
    """Connect to already validated IPs while retaining TLS hostname validation."""
    def __init__(self, host, addresses, timeout):
        super().__init__(host, port=443, timeout=timeout, context=ssl.create_default_context())
        self.addresses = addresses

    def connect(self):
        last, deadline = None, time.monotonic() + self.timeout
        for address in self.addresses:
            raw = None
            try:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                raw = socket.create_connection((address, 443), timeout=remaining)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                raw.settimeout(remaining)
                self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
                return
            except OSError as error:
                if raw is not None:
                    raw.close()
                last = error
        raise last or OSError('No public address')


def _decode(raw, response):
    charset = response.headers.get_content_charset()
    if not charset:
        match = re.search(br'charset\s*=\s*["\']?([a-zA-Z0-9_-]+)', raw[:8192])
        charset = match[1].decode('ascii') if match else 'utf-8'
    if charset.lower().replace('_', '-') not in ('utf-8', 'utf8', 'gbk', 'gb2312', 'gb18030', 'big5', 'iso-8859-1'):
        charset = 'utf-8'
    return raw.decode('gb18030' if charset.lower() in ('gbk', 'gb2312') else charset, errors='replace')


def _fetch(url, hosts):
    deadline, current, redirects, attempts = time.monotonic() + TOTAL_SECONDS, url, 0, 0
    while time.monotonic() < deadline:
        current = _url(current, hosts)
        parsed = urlsplit(current)
        addresses = _addresses(parsed.hostname)
        connection = _PinnedHTTPSConnection(parsed.hostname, addresses,
                                             min(TIMEOUT, max(.1, deadline - time.monotonic())))
        try:
            path = quote(parsed.path or '/', safe='/%:@!$&\'()*+,;=-._~')
            if parsed.query:
                path += '?' + quote(parsed.query, safe='=&%+/:?@!$\'()*,-._~')
            connection.request('GET', path, headers={'User-Agent': 'BindingResourceReader/1.0',
                               'Accept': 'text/html,application/xhtml+xml,application/rss+xml,application/atom+xml,application/xml,text/xml,text/plain;q=0.8',
                               'Accept-Encoding': 'identity', 'Connection': 'close'})
            response = connection.getresponse()
            if response.status in (301, 302, 303, 307, 308):
                location = response.getheader('Location')
                if not location or redirects >= MAX_REDIRECTS:
                    raise DiscoveryError('来源重定向次数过多，请手动打开页面核对', code='redirect', blocked=True)
                current = _url(urljoin(current, location), hosts)
                redirects += 1
                continue
            length = response.getheader('Content-Length')
            if length is not None and (not length.isdigit() or int(length) > MAX_BYTES):
                raise DiscoveryError('来源页面超过 2 MiB 限制', code='too_large', blocked=True)
            encoding = response.getheader('Content-Encoding', 'identity').lower()
            if encoding not in ('', 'identity'):
                raise DiscoveryError('来源返回压缩页面，请使用页面粘贴导入', code='encoding', blocked=True)
            content_type = response.headers.get_content_type()
            if content_type not in ('text/html', 'application/xhtml+xml', 'application/rss+xml',
                                    'application/atom+xml', 'application/xml', 'text/xml', 'text/plain'):
                raise DiscoveryError('来源没有返回网页文本', code='content_type', blocked=True)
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
                chunks.append(chunk)
                size += len(chunk)
                if size > MAX_BYTES:
                    raise DiscoveryError('来源页面超过 2 MiB 限制', code='too_large', blocked=True)
            if length is not None and size != int(length):
                raise HTTPException('Incomplete source response')
            text = _decode(b''.join(chunks), response)
            _challenge(text)
            if response.status in (401, 403, 429):
                raise DiscoveryError('来源拒绝访问或要求验证，可手动打开后粘贴页面内容', code='blocked', blocked=True)
            if response.status != 200:
                raise DiscoveryError(f'来源返回 HTTP {response.status}，请稍后重试')
            return current, text
        except (OSError, HTTPException):
            attempts += 1
            if attempts >= 2:
                raise DiscoveryError('来源连接失败或超时，可手动打开后粘贴页面内容') from None
        finally:
            connection.close()
    raise DiscoveryError('来源读取超时，可手动打开后粘贴页面内容')


def _challenge(text):
    sample = text[:100000].casefold()
    title = re.search(r'<title[^>]*>(.*?)</title>', sample, re.S)
    title = title[1] if title else ''
    if (any(marker in sample for marker in ('/cdn-cgi/challenge-platform', 'cf-chl-', 'checking your browser',
                                           '请完成验证后继续访问', '访问过于频繁', '机器人验证', '系统正在设置安全验证'))
            or any(marker in title for marker in ('just a moment', 'attention required', '安全验证', '安全检查', '人机验证'))):
        raise DiscoveryError('来源要求安全验证，自动读取已停止；请手动打开并粘贴页面内容', code='challenge', blocked=True)


_VOID = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr'}
_IGNORE = {'script', 'style', 'noscript', 'template', 'iframe', 'nav', 'footer'}


class _Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack, self.links, self.text, self.article_text, self.content_text = [], [], [], [], []
        self.h1, self.title, self.images, self.meta = [], [], [], {}
        self.cards, self.card_count, self.anchor = {}, 0, None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        ignored = any(entry['tag'] in _IGNORE for entry in self.stack)
        card = next((entry['card'] for entry in reversed(self.stack) if entry.get('card')), None)
        if tag == 'article':
            self.card_count += 1
            card = self.card_count
        entry = {'tag': tag, 'card': card, 'content': any(name in attrs.get('class', '').split()
                  for name in ('entry-content', 'article-content', 'post-content', 'content-body'))}
        if tag not in _VOID:
            self.stack.append(entry)
        if ignored or tag in _IGNORE:
            return
        if tag == 'a' and attrs.get('href'):
            self.anchor = {'href': attrs['href'], 'text': [], 'title': attrs.get('title', ''),
                           'heading': any(re.fullmatch('h[1-6]', e['tag']) for e in self.stack),
                           'card': card, 'image': ''}
            self.links.append(self.anchor)
        if tag == 'img':
            src = attrs.get('data-src') or attrs.get('data-original') or attrs.get('src', '')
            if src:
                self.images.append(src)
                if card and card not in self.cards:
                    self.cards[card] = src
                if self.anchor is not None:
                    self.anchor['image'] = self.anchor['image'] or src
                    if not self.anchor['text'] and attrs.get('alt'):
                        self.anchor['text'].append(attrs['alt'])
        if tag == 'meta':
            key = attrs.get('property', attrs.get('name', '')).lower()
            if key and attrs.get('content'):
                self.meta.setdefault(key, attrs['content'])

    def handle_endtag(self, tag):
        if tag == 'a':
            self.anchor = None
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index]['tag'] == tag:
                del self.stack[index:]
                break

    def handle_data(self, data):
        text = re.sub(r'\s+', ' ', data).strip()
        if not text or any(e['tag'] in _IGNORE for e in self.stack):
            return
        tags = {entry['tag'] for entry in self.stack}
        if 'title' in tags:
            self.title.append(text)
            return
        if 'header' in tags and 'article' not in tags:
            return
        if 'h1' in tags:
            self.h1.append(text)
        self.text.append(text)
        if 'article' in tags:
            self.article_text.append(text)
        if any(entry['content'] for entry in self.stack):
            self.content_text.append(text)
        if self.anchor is not None:
            self.anchor['text'].append(text)


def _page(content):
    if not isinstance(content, str) or not content.strip():
        raise DiscoveryError('请提供页面 HTML 或文本', code='invalid_page')
    if len(content.encode('utf-8')) > MAX_BYTES:
        raise DiscoveryError('页面内容超过 2 MiB 限制', code='too_large', blocked=True)
    _challenge(content)
    page = _Page()
    page.feed(content)
    page.close()
    return page


def _poster(page, base):
    choices = [page.meta.get('og:image'), *page.images]
    for value in choices:
        if value:
            try:
                return _url(urljoin(base, value))
            except DiscoveryError:
                pass
    return ''


def _candidate_key(url):
    """Normalize a result URL for de-duplication without changing the link.

    Tracking parameters are ignored only for identity.  The original URL is
    retained in the result because it is the evidence the administrator may
    open and inspect.
    """
    try:
        parsed = urlsplit(url)
        query = [(key, value) for key, value in parse_qsl(parsed.query, keep_blank_values=True)
                 if not key.casefold().startswith('utm_') and key.casefold() not in {'from', 'ref', 'source'}]
        return urlunsplit((parsed.scheme.lower(), (parsed.hostname or '').lower(), parsed.path or '/',
                           urlencode(sorted(query)), ''))
    except (TypeError, ValueError):
        return url


def _cloud_links(text):
    if not isinstance(text, str):
        return []
    values = re.findall(r'https://(?:pan\.baidu\.com|pan\.quark\.cn|(?:www\.)?115\.com|(?:www\.)?123[^/\s<>"\']+\.com|cloud\.189\.cn)/[^\s<>"\']+', text)
    return list(dict.fromkeys(value.rstrip('。，、；;）)】]') for value in values))[:20]


def _cloud_type(links):
    for link in links:
        host = (urlsplit(link).hostname or '').lower()
        if 'baidu' in host:
            return 'baidu'
        if 'quark' in host:
            return 'quark'
        if '115' in host:
            return '115'
        if '123' in host:
            return '123'
        if '189' in host:
            return 'tianyi'
    return ''


def _finish_search(source, keyword, page, items):
    unique, seen = [], set()
    for item in items:
        url = item.get('url', '') if isinstance(item, dict) else ''
        key = _candidate_key(url)
        if not url or key in seen:
            continue
        seen.add(key)
        item = dict(item)
        item.setdefault('source_id', source.get('id', ''))
        item.setdefault('source_name', source.get('name', ''))
        item.setdefault('cloud_links', _cloud_links(item.get('description', '')))
        item.setdefault('cloud_type', _cloud_type(item.get('cloud_links', [])))
        unique.append(item)
        if len(unique) >= MAX_SEARCH_ITEMS:
            break
    has_more = len(unique) >= MAX_SEARCH_ITEMS and page < MAX_SEARCH_PAGE
    return {'source_id': source.get('id', ''), 'source_name': source.get('name', ''),
            'keyword': keyword.strip(), 'page': page, 'items': unique,
            'has_more': has_more,
            'next_page': page + 1 if has_more else None, 'blocked': False}


def _search_html(source, keyword, page):
    base, hosts = _source(source)
    parsed = urlsplit(base)
    search_param = source.get('search_param', 's')
    page_param = source.get('page_param', 'page')
    if not isinstance(search_param, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,30}', search_param):
        raise DiscoveryError('资源来源搜索参数不安全', code='invalid_source', blocked=True)
    if not isinstance(page_param, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,30}', page_param):
        raise DiscoveryError('资源来源分页参数不安全', code='invalid_source', blocked=True)
    query = [(key, value) for key, value in parse_qsl(parsed.query) if key not in {search_param, page_param}]
    query.append((search_param, keyword.strip()))
    if page > 1:
        query.append((page_param, str(page)))
    target = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(query), ''))
    url, content = _fetch(target, hosts)
    page_obj, items, seen = _page(content), [], set()
    for link in sorted(page_obj.links, key=lambda item: not item['heading']):
        title = ' '.join(link['text']).strip() or link['title'].strip()
        if not title or len(title) > 300 or not (link['heading'] or link['card']):
            continue
        try:
            article = _url(urljoin(url, link['href']), hosts)
        except DiscoveryError:
            continue
        path = urlsplit(article).path.lower()
        if (_candidate_key(article) in seen or (path == '/' and not re.search(r'(?:^|&)p=\d+', urlsplit(article).query))
                or re.match(r'^/(?:category|tag|author|page|wp-admin|wp-content)(?:/|$)', path)):
            continue
        seen.add(_candidate_key(article))
        image = link['image'] or page_obj.cards.get(link['card'], '')
        try:
            image = _url(urljoin(url, image)) if image else ''
        except DiscoveryError:
            image = ''
        items.append({'title': title, 'url': article, 'poster_url': image,
                      'description': '', 'pub_date': '', 'tags': []})
        if len(items) == MAX_SEARCH_ITEMS:
            break
    return _finish_search(source, keyword, page, items)


def _xml_text(element, names):
    for child in list(element):
        if child.tag.rsplit('}', 1)[-1].lower() in names:
            return ''.join(child.itertext()).strip()
    return ''


def _feed_root(content):
    """Validate a feed root; well-formed arbitrary XML is not an RSS feed."""
    try:
        if re.search(r'<!DOCTYPE|<!ENTITY', content, re.I):
            raise ValueError
        root = ET.fromstring(content)
        tag = root.tag.rsplit('}', 1)[-1].lower()
        if tag == 'rss' and any(child.tag.rsplit('}', 1)[-1].lower() == 'channel' for child in root):
            return root
        if root.tag == '{http://www.w3.org/2005/Atom}feed' or root.tag == 'feed':
            return root
        if root.tag == '{http://www.w3.org/1999/02/22-rdf-syntax-ns#}RDF' and any(
                child.tag == '{http://purl.org/rss/1.0/}channel' for child in root):
            return root
        raise ValueError
    except (ET.ParseError, ValueError, TypeError):
        raise DiscoveryError('资源来源 RSS/Atom 格式无法解析', code='invalid_feed') from None


def _search_rss(source, keyword, page, fetched=None):
    base, hosts = _source(source)
    final, content = fetched if fetched is not None else _fetch(base, hosts)
    root = _feed_root(content)
    query = keyword.casefold().strip()
    entries = []
    for node in root.iter():
        if node.tag.rsplit('}', 1)[-1].lower() not in {'item', 'entry'}:
            continue
        title = _xml_text(node, {'title'})
        description = _xml_text(node, {'description', 'summary', 'content', 'encoded'})
        link = _xml_text(node, {'link'})
        if not link:
            for child in list(node):
                if child.tag.rsplit('}', 1)[-1].lower() == 'link':
                    if child.attrib.get('rel', 'alternate') != 'alternate':
                        continue
                    link = child.attrib.get('href', '')
                    if link:
                        break
        if not title or not link or (query and query not in (title + ' ' + description).casefold()):
            continue
        try:
            link = _url(urljoin(final, link), hosts)
        except DiscoveryError:
            continue
        image = ''
        for child in node.iter():
            tag = child.tag.rsplit('}', 1)[-1].lower()
            if (tag in {'thumbnail', 'content', 'enclosure'} and child.attrib.get('url')
                    and (tag != 'enclosure' or child.attrib.get('type', '').startswith('image/'))):
                try:
                    image = _url(urljoin(final, child.attrib['url']))
                except DiscoveryError:
                    image = ''
                if image:
                    break
        links = _cloud_links(description)
        entries.append({'title': title[:300], 'url': link, 'poster_url': image,
                        'description': description[:20000], 'pub_date': _xml_text(node, {'pubdate', 'published', 'updated'}),
                        'tags': [text for child in list(node) if child.tag.rsplit('}', 1)[-1].lower() == 'category'
                                 for text in [child.attrib.get('term') or ''.join(child.itertext()).strip()] if text],
                        'cloud_links': links, 'cloud_type': _cloud_type(links)})
    unique = {item['url']: item for item in entries}
    entries = list(unique.values())
    start = (page - 1) * MAX_SEARCH_ITEMS
    result = _finish_search(source, keyword, page, entries[start:start + MAX_SEARCH_ITEMS])
    result['has_more'] = len(entries) > start + MAX_SEARCH_ITEMS and page < MAX_SEARCH_PAGE
    result['next_page'] = page + 1 if result['has_more'] else None
    return result


def search(source, keyword, *, page=1, _fetched=None):
    if not isinstance(keyword, str) or not keyword.strip() or len(keyword) > 200:
        raise DiscoveryError('搜索词长度为 1–200 字', code='invalid_keyword')
    if type(page) is not int or not 1 <= page <= MAX_SEARCH_PAGE:
        raise DiscoveryError(f'页码必须是 1–{MAX_SEARCH_PAGE} 的整数', code='invalid_page')
    kind = source_kind(source)
    return _search_rss(source, keyword, page, _fetched) if kind == 'rss' else _search_html(source, keyword, page)


def probe(source):
    """Read only the configured source landing page and return safe health data."""
    base, hosts = _source(source)
    kind = source_kind(source)
    final, content = _fetch(base, hosts)
    if kind == 'rss':
        _feed_root(content)
    else:
        _page(content)
    return {'source_id': source.get('id', ''), 'source_name': source.get('name', ''),
            'status': 'available', 'url': final, 'content_type': 'feed' if kind == 'rss' else 'html'}


def parse_paste(source, content, url=''):
    base, hosts = _source(source)
    page_url = _url(url, hosts) if url else ''
    page = _page(content)
    is_html = bool(re.search(r'<[a-zA-Z][^>]*>', content))
    lines = page.content_text or page.article_text or page.text
    description = '\n'.join(lines) if is_html else content.strip()
    title = (' '.join(page.h1) or page.meta.get('og:title') or ' '.join(page.title)).strip()
    if not title:
        title = next((line.strip() for line in description.splitlines() if line.strip()), '')
    if not description:
        raise DiscoveryError('页面未包含可读取的正文，可粘贴资源说明文本', code='invalid_page')
    truncated = len(description) > 20000
    description = description[:20000]
    shares = {'baidu': '', 'quark': ''}
    values = [link['href'] for link in page.links] + re.findall(r'https://pan\.(?:baidu\.com|quark\.cn)/s/[^\s<>"\']+', description)
    for value in values:
        try:
            value = _url(value.rstrip('。，、；;）)】]'), keep_fragment=True)
            parsed = urlsplit(value)
        except DiscoveryError:
            continue
        drive = {'pan.baidu.com': 'baidu', 'pan.quark.cn': 'quark'}.get(parsed.hostname)
        if drive and parsed.path.startswith('/s/') and parsed.path[3:] and not shares[drive]:
            shares[drive] = value
    return {'source_id': source.get('id', ''), 'source_page': page_url, 'title': title[:200],
            'year': None, 'season': None, 'description': description,
            'poster_url': _poster(page, page_url or base),
            'baidu_url': shares['baidu'], 'quark_url': shares['quark'],
            'baidu_folder': '', 'quark_folder': '', 'analysis': analyze(description),
            'truncated': truncated, 'submitted': False, 'completion_verified': False}


def inspect(source, url):
    _, hosts = _source(source)
    target = _url(url, hosts)
    final, content = _fetch(target, hosts)
    return parse_paste(source, content, final)
