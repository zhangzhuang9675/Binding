"""Public hot-title metadata, with bounded reads and no transfer side effects.

The recent-hot and legacy subject-list formats are also used by CAS-x and
CloudSaver. This adapter uses no upstream credentials or simulated fallback.
"""
import json
import re
import threading
import time
from functools import partial
from http.client import HTTPException, HTTPResponse
from urllib.parse import urlencode, urlsplit

from .resource_discovery import DiscoveryError, _addresses, _PinnedHTTPSConnection, _url


MAX_BYTES = 2 * 1024 * 1024
TIMEOUT = 6
TOTAL_SECONDS = 12
MAX_ITEMS = 100
HOSTS = frozenset({'m.douban.com', 'movie.douban.com'})
KINDS = frozenset({'movie', 'tv'})
_DNS_SLOT = threading.BoundedSemaphore(1)


def _resolve_addresses(host, deadline):
    """Bound resolver waits without accumulating abandoned DNS threads."""
    slot, done, result = _DNS_SLOT, threading.Event(), {}
    if not slot.acquire(blocking=False):
        raise DiscoveryError('热门榜单域名解析尚未结束，请稍后重试', code='unavailable')

    def resolve():
        try:
            result['addresses'] = _addresses(host)
        except DiscoveryError as error:
            result['error'] = error
        except Exception:
            result['error'] = DiscoveryError('热门榜单域名无法解析', code='unavailable')
        finally:
            slot.release()
            done.set()

    try:
        threading.Thread(target=resolve, name='binding-hot-dns', daemon=True).start()
    except RuntimeError:
        slot.release()
        raise DiscoveryError('热门榜单域名解析暂不可用', code='unavailable') from None
    remaining = deadline - time.monotonic()
    if remaining <= 0 or not done.wait(remaining):
        raise DiscoveryError('热门榜单域名解析超时', code='unavailable')
    if 'error' in result:
        raise result['error']
    return result['addresses']


class _DeadlineSocket:
    """Refresh the absolute budget for every receive, including framing."""
    def __init__(self, sock, deadline):
        self.sock, self.deadline = sock, deadline

    def recv_into(self, *args, **kwargs):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        self.sock.settimeout(min(TIMEOUT, remaining))
        return self.sock.recv_into(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self.sock, name)


class _DeadlineResponse(HTTPResponse):
    def __init__(self, *args, deadline, **kwargs):
        super().__init__(*args, **kwargs)
        try:
            # Install before HTTPConnection.getresponse calls begin(), so the
            # status line, headers and chunk sizes obey the same absolute budget.
            self.fp.raw._sock = _DeadlineSocket(self.fp.raw._sock, deadline)
        except (AttributeError, TypeError):
            self.close()
            raise DiscoveryError('热门榜单响应读取方式暂不支持', code='unavailable') from None


def _fetch_json(url):
    """Read one fixed-host HTTPS response without redirects or credentials."""
    url = _url(url, HOSTS)
    parsed = urlsplit(url)
    deadline = time.monotonic() + TOTAL_SECONDS
    addresses = _resolve_addresses(parsed.hostname, deadline)
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise DiscoveryError('热门榜单读取超时', code='unavailable')
    connection = _PinnedHTTPSConnection(parsed.hostname, addresses, min(TIMEOUT, remaining))
    connection.response_class = partial(_DeadlineResponse, deadline=deadline)

    def set_timeout():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        if connection.sock is not None:
            connection.sock.settimeout(min(TIMEOUT, remaining))

    try:
        connection.connect()
        set_timeout()
        path = parsed.path or '/'
        if parsed.query:
            path += '?' + parsed.query
        connection.request('GET', path, headers={
            'User-Agent': 'Mozilla/5.0 (compatible; BindingHotTitles/1.0)',
            'Accept': 'application/json', 'Referer': 'https://m.douban.com/',
            'Accept-Encoding': 'identity', 'Connection': 'close',
        })
        set_timeout()
        response = connection.getresponse()
        if response.status in (301, 302, 303, 307, 308):
            raise DiscoveryError('热门榜单返回重定向，已停止读取', code='redirect', blocked=True)
        if response.status in (401, 403, 429):
            raise DiscoveryError('热门榜单拒绝访问或要求验证', code='blocked', blocked=True)
        if response.status != 200:
            raise DiscoveryError(f'热门榜单返回 HTTP {response.status}', code='http_error')
        length = response.getheader('Content-Length')
        if length is not None and (len(length) > len(str(MAX_BYTES)) or not length.isascii()
                                   or not length.isdigit() or int(length) > MAX_BYTES):
            raise DiscoveryError('热门榜单超过 2 MiB 限制', code='too_large', blocked=True)
        if response.getheader('Content-Encoding', 'identity').lower() not in ('', 'identity'):
            raise DiscoveryError('热门榜单返回不支持的压缩格式', code='encoding', blocked=True)
        if response.headers.get_content_type() not in ('application/json', 'text/json'):
            raise DiscoveryError('热门榜单没有返回 JSON 数据', code='content_type', blocked=True)
        chunks, size = [], 0
        while True:
            set_timeout()
            chunk = response.read1(min(65536, MAX_BYTES + 1 - size))
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
            if size > MAX_BYTES:
                raise DiscoveryError('热门榜单超过 2 MiB 限制', code='too_large', blocked=True)
        set_timeout()
        if length is not None and size != int(length):
            raise HTTPException('Incomplete hot-title response')
        try:
            return json.loads(b''.join(chunks).decode('utf-8-sig'))
        except (ValueError, UnicodeError, RecursionError):
            raise DiscoveryError('热门榜单 JSON 数据无效', code='invalid_response') from None
    except (OSError, HTTPException):
        raise DiscoveryError('热门榜单连接失败或超时', code='unavailable') from None
    finally:
        connection.close()


def _poster(value):
    """Keep only public Douban image URLs; metadata never triggers image reads."""
    if not isinstance(value, str):
        return ''
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or '').lower()
        if not re.fullmatch(r'img\d+\.doubanio\.com', host):
            return ''
        return _url(value, {host})
    except (DiscoveryError, ValueError):
        return ''


def _items(payload, kind, source, limit):
    key = 'items' if source == 'douban_recent_hot' else 'subjects'
    if not isinstance(payload, dict) or not isinstance(payload.get(key), list):
        raise DiscoveryError('热门榜单数据结构无效', code='invalid_response')
    result, seen = [], set()
    # The provider is asked for at most MAX_ITEMS. Bound malformed responses too.
    for rank, raw in enumerate(payload[key][:MAX_ITEMS], start=1):
        if not isinstance(raw, dict):
            continue
        identifier = raw.get('id')
        if isinstance(identifier, int) and not isinstance(identifier, bool):
            identifier = str(identifier)
        title = raw.get('title')
        if (not isinstance(identifier, str) or not re.fullmatch(r'[0-9]{1,20}', identifier)
                or identifier in seen or not isinstance(title, str)):
            continue
        title = title.strip()
        if not title or len(title) > 300 or any(ord(char) < 32 for char in title):
            continue
        seen.add(identifier)
        pic = raw.get('pic')
        pic = pic if isinstance(pic, dict) else {}
        poster = _poster(pic.get('normal')) or _poster(pic.get('large')) or _poster(raw.get('cover'))
        item = {'provider_key': f'douban:{kind}/{identifier}', 'title': title,
                'media_type': kind, 'rank': rank, 'poster_url': poster,
                'provider_url': f'https://movie.douban.com/subject/{identifier}/'}
        year = raw.get('year')
        if isinstance(year, (int, str)) and re.fullmatch(r'[0-9]{4}', str(year)):
            item['year'] = str(year)
        result.append(item)
        if len(result) >= limit:
            break
    if not result:
        raise DiscoveryError('热门榜单没有可用作品', code='empty')
    return result


def _provider(kind, limit):
    params = {'start': 0, 'limit': limit}
    if kind == 'tv':
        params['type'] = 'tv'
    recent_url = f'https://m.douban.com/rexxar/api/v2/subject/recent_hot/{kind}?' + urlencode(params)
    fallback_url = 'https://movie.douban.com/j/search_subjects?' + urlencode({
        'type': kind, 'tag': '热门', 'page_limit': limit, 'page_start': 0})
    primary_error = None
    for source, url in (('douban_recent_hot', recent_url), ('douban_search_subjects', fallback_url)):
        provider = {'media_type': kind, 'source': source, 'url': url,
                    'fallback': source == 'douban_search_subjects'}
        if primary_error is not None:
            provider.update(primary_error_code=primary_error.code, primary_error=str(primary_error))
        try:
            items = _items(_fetch_json(url), kind, source, limit)
            provider.update(status='available', error_code='', error='', count=len(items))
            return items, provider
        except DiscoveryError as error:
            if primary_error is None:
                primary_error = error
                continue
            provider.update(status='unavailable', error_code=error.code, error=str(error), count=0)
            return [], provider


def fetch_hot(kinds, limit=30):
    """Return actual ranked metadata and an explicit status for every kind.

    ``limit`` bounds each kind, rather than inventing a combined cross-list rank.
    An unavailable kind cannot discard a successful other kind. A compatibility
    fallback is identified in its provider status and never synthesizes titles.
    """
    if (not isinstance(kinds, (list, tuple, set, frozenset)) or not kinds
            or any(not isinstance(kind, str) or kind not in KINDS for kind in kinds)):
        raise ValueError('作品类型只能选择 movie 和 tv')
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_ITEMS:
        raise ValueError(f'热门榜单数量应为 1–{MAX_ITEMS}')
    result = {'items': [], 'providers': []}
    for kind in dict.fromkeys(kinds):
        items, provider = _provider(kind, limit)
        result['items'].extend(items)
        result['providers'].append(provider)
    return result
