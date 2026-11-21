"""Read-only clients for explicitly configured resource search services.

The configured service may intentionally be on localhost or a LAN. Results are
untrusted public evidence, never additional request targets. No service here has
a reliable common page cursor: CloudSaver's cursor belongs to each individual
channel, and net's ``d`` means search depth. Only page one is supported.
"""
import html
import hashlib
import json
import re
import threading
import time
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

import requests
from urllib3.exceptions import HTTPError, ReadTimeoutError

from .resource_discovery import DiscoveryError, _candidate_key, _url


MAX_BYTES = 2 * 1024 * 1024
MAX_ITEMS = 30
TOTAL_SECONDS = 20
TIMEOUT = (3.05, 20)
TOKEN_TTL = 300
_TOKEN_CACHE = {}
_TOKEN_LOCK = threading.Lock()
_AUTH_LOCKS = [threading.Lock() for _ in range(16)]
KINDS = {'cloudsaver', 'pansou', 'pansousuo', 'net'}
PAN_TYPES = 'baidu,aliyun,quark,tianyi,uc,115,pikpak,xunlei,123,mobile'
_CLOUD_HOSTS = {
    'pan.baidu.com': 'baidu', 'pan.quark.cn': 'quark', 'drive.uc.cn': 'uc',
    'www.alipan.com': 'aliyun', 'alipan.com': 'aliyun',
    'www.aliyundrive.com': 'aliyun', 'aliyundrive.com': 'aliyun',
    '115.com': '115', 'www.115.com': '115', '115cdn.com': '115',
    'www.115cdn.com': '115', 'anxia.com': '115',
    '123pan.com': '123', 'www.123pan.com': '123', '123pan.cn': '123',
    'www.123pan.cn': '123', 'www.123684.com': '123', 'www.123865.com': '123',
    'www.123912.com': '123', 'www.123952.com': '123',
    'cloud.189.cn': 'tianyi', 'pan.xunlei.com': 'xunlei',
    'mypikpak.com': 'pikpak', 'www.mypikpak.com': 'pikpak', 'yun.139.com': 'mobile',
}
_CREDENTIAL_KEYS = {'token', 'access_token', 'api_token', 'apikey', 'api_key',
                    'authorization', 'auth', 'password', 'secret'}
_ERRORS = {
    'unconfigured': '资源服务尚未完成配置',
    'auth_required': '资源服务鉴权失败，请核对凭据',
    'invalid_response': '资源服务返回的内容无法识别',
    'timeout': '资源服务请求超时，请稍后重试',
    'network': '资源服务连接失败，请稍后重试',
}


def _error(code):
    return DiscoveryError(_ERRORS[code], code=code)


def _source(source):
    if not isinstance(source, dict) or source.get('enabled', True) is not True:
        raise DiscoveryError('请选择已启用的资源来源', code='disabled', blocked=True)
    kind = source.get('kind')
    if not isinstance(kind, str) or kind not in KINDS:
        raise DiscoveryError('该资源来源类型暂不支持', code='unsupported_source', blocked=True)
    value = source.get('url')
    if not isinstance(value, str) or not value.strip():
        raise _error('unconfigured')
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or '').encode('idna').decode('ascii')
        if (len(value) > 4000 or '\\' in value or any(c.isspace() or ord(c) < 32 for c in value)
                or parsed.scheme not in ('http', 'https') or not host or parsed.username is not None
                or parsed.password is not None or parsed.query or parsed.fragment
                or not re.fullmatch(r'[a-zA-Z0-9.:-]+', host) or parsed.port == 0):
            raise ValueError
        base = urlunsplit((parsed.scheme, parsed.netloc, parsed.path.rstrip('/'), '', ''))
    except (ValueError, UnicodeError):
        raise DiscoveryError('资源服务地址格式不安全', code='unsafe_url', blocked=True) from None
    token = source.get('_api_token', '')
    if (not isinstance(token, str) or len(token) > 8192
            or any(ord(c) < 33 or ord(c) > 126 for c in token)):
        raise _error('unconfigured')
    if kind == 'cloudsaver' and not (isinstance(source.get('username'), str)
            and source['username'].strip() and isinstance(source.get('_password'), str)
            and source['_password']):
        raise _error('unconfigured')
    proxy = source.get('proxy_url', '')
    if proxy:
        try:
            parsed_proxy = urlsplit(proxy)
            if (parsed_proxy.scheme != 'http' or not parsed_proxy.hostname
                    or parsed_proxy.username is not None or parsed_proxy.password is not None
                    or parsed_proxy.path not in ('', '/') or parsed_proxy.query or parsed_proxy.fragment
                    or parsed_proxy.port == 0):
                raise ValueError
            proxy = urlunsplit((parsed_proxy.scheme, parsed_proxy.netloc, '', '', ''))
        except (ValueError, UnicodeError):
            raise DiscoveryError('资源服务代理地址格式不安全', code='unsafe_url', blocked=True) from None
    return kind, base, token, proxy


class _DeadlineSocket:
    """Recompute the remaining body budget before every underlying receive.

    A timeout set only before read1 is insufficient for chunk framing: a
    buffered readline can perform many receives while a peer drips bytes.
    """
    def __init__(self, sock, deadline):
        self.sock, self.deadline = sock, deadline

    def recv_into(self, *args, **kwargs):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        self.sock.settimeout(min(TIMEOUT[1], remaining))
        return self.sock.recv_into(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self.sock, name)


def _request(session, base, path, *, token='', params=None, payload=None):
    """Bound JSON body reads; never expose upstream errors or credentials.

    Requests handles connect/response headers with its normal connect and
    inactivity timeouts. The absolute deadline is enforced after headers arrive,
    including chunk framing. CPython's buffered SocketIO is required; an
    unsupported transport layout fails closed rather than reading unboundedly.
    """
    deadline = time.monotonic() + TOTAL_SECONDS
    headers = {'Accept': 'application/json', 'Accept-Encoding': 'identity',
               'User-Agent': 'BindingResourceReader/1.0'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    try:
        with session.request('POST' if payload is not None else 'GET', base + path,
                             params=params, json=payload, headers=headers, timeout=TIMEOUT,
                             allow_redirects=False, stream=True) as response:
            if response.status_code in (401, 403):
                raise _error('auth_required')
            if 300 <= response.status_code < 400:
                raise _error('invalid_response')
            if response.status_code != 200:
                raise _error('network')
            length = response.headers.get('Content-Length')
            if length is not None and (not length.isdigit() or int(length) > MAX_BYTES):
                raise _error('invalid_response')
            content_type = response.headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
            if (content_type != 'application/json' and not content_type.endswith('+json')):
                raise _error('invalid_response')
            if response.headers.get('Content-Encoding', 'identity').lower() not in ('', 'identity'):
                raise _error('invalid_response')
            # urllib3's proxy response wraps the socket in a tunnel object
            # whose private layout differs across urllib3 versions. The
            # bounded read1 loop still enforces the absolute body deadline
            # for proxy traffic, while direct connections keep the stricter
            # per-receive socket deadline.
            if not session.proxies:
                socket_io = response.raw._fp.fp.raw
                socket_io._sock = _DeadlineSocket(socket_io._sock, deadline)
            chunks, size = [], 0
            while True:
                if time.monotonic() >= deadline:
                    raise _error('timeout')
                chunk = response.raw.read1(min(65536, MAX_BYTES + 1 - size), decode_content=False)
                if time.monotonic() >= deadline:
                    raise _error('timeout')
                if not chunk:
                    break
                if not isinstance(chunk, bytes):
                    raise _error('invalid_response')
                size += len(chunk)
                if size > MAX_BYTES:
                    raise _error('invalid_response')
                chunks.append(chunk)
            if length is not None and size != int(length):
                raise _error('invalid_response')
            try:
                return json.loads(b''.join(chunks).decode('utf-8-sig'))
            except (ValueError, UnicodeError, RecursionError):
                raise _error('invalid_response') from None
    except DiscoveryError:
        raise
    except (requests.Timeout, ReadTimeoutError, TimeoutError):
        raise _error('timeout') from None
    except (requests.RequestException, HTTPError, OSError):
        raise _error('network') from None
    except (AttributeError, TypeError, ValueError):
        raise _error('invalid_response') from None


def _login(session, base, source):
    result = _request(session, base, '/api/user/login',
                      payload={'username': source['username'], 'password': source['_password']})
    if not isinstance(result, dict):
        raise _error('invalid_response')
    if result.get('success') is not True:
        raise _error('auth_required')
    data = result.get('data')
    token = data.get('token') if isinstance(data, dict) else None
    if (not isinstance(token, str) or not token or len(token) > 8192
            or any(ord(c) < 33 or ord(c) > 126 for c in token)):
        raise _error('invalid_response')
    return token


def _auth_token(session, base, source, *, refresh=False):
    # Do not retain plaintext passwords or revisions in cache identity. A
    # credential change invalidates a token even for direct callers without a
    # persisted revision. Fixed lock shards keep both cache and locks bounded.
    key = hashlib.sha256(json.dumps([base, source['username'], source['_password'],
            source.get('_api_token', ''), source.get('_secret_revision', '')]).encode()).hexdigest()
    with _AUTH_LOCKS[int(key[:2], 16) % len(_AUTH_LOCKS)]:
        with _TOKEN_LOCK:
            now = time.monotonic()
            for expired in [item for item, value in _TOKEN_CACHE.items() if value[0] <= now]:
                _TOKEN_CACHE.pop(expired, None)
            cached = _TOKEN_CACHE.get(key)
        if not refresh:
            if cached:
                return cached[1]
            if source.get('_api_token'):
                return source['_api_token']
        token = _login(session, base, source)
        with _TOKEN_LOCK:
            if len(_TOKEN_CACHE) >= 64:
                _TOKEN_CACHE.pop(next(iter(_TOKEN_CACHE)))
            _TOKEN_CACHE[key] = (time.monotonic() + TOKEN_TTL, token)
        return token


def _text(value, secrets, limit=20000):
    if not isinstance(value, str):
        return ''
    value = re.sub(r'<(?:script|style)\b[^>]*>.*?</(?:script|style)>', '', value, flags=re.I | re.S)
    value = re.sub(r'<(?:br\b[^>]*|/(?:p|div|li))>', '\n', value, flags=re.I)
    value = html.unescape(re.sub(r'<[^>]*>', '', value)).strip()
    for secret in secrets:
        if secret:
            value = value.replace(secret, '[已隐藏]')
    return value[:limit]


def _public(value, secrets):
    if not isinstance(value, str) or any(secret and secret in unquote(value) for secret in secrets):
        return ''
    try:
        value = _url(value.rstrip('。，、；;）)】]'), keep_fragment=True)
        parsed = urlsplit(value)
        fields = parse_qsl(parsed.query) + parse_qsl(parsed.fragment)
        if any(key.lower() in _CREDENTIAL_KEYS for key, _ in fields):
            return ''
        return value
    except DiscoveryError:
        return ''


def _cloud(value, secrets):
    value = _public(value, secrets)
    if not value:
        return '', ''
    parsed = urlsplit(value)
    kind = _CLOUD_HOSTS.get(parsed.hostname.lower(), '')
    if (not kind or not parsed.path or parsed.path == '/'
            or (kind not in {'tianyi', 'mobile'} and not parsed.path.startswith('/s/'))):
        return '', ''
    return value, kind


def _links(values, description, secrets):
    values = list(values) if isinstance(values, list) else []
    values.extend(re.findall(r'https://[^\s<>"\']+', description))
    links, drive = [], ''
    for value in values:
        if isinstance(value, dict):
            value = value.get('url') or value.get('link')
        link, kind = _cloud(value, secrets)
        if link and link not in links:
            links.append(link)
            drive = drive or kind
        if len(links) == 20:
            break
    return links, drive


def _item(row, secrets, *, cloud_only=False):
    if not isinstance(row, dict):
        return None
    title = row.get('title') or row.get('taskname') or row.get('completeTitle') or row.get('note') or ''
    description = row.get('description') or row.get('desc') or row.get('content') or row.get('note') or ''
    description = _text(description, secrets)
    values = row.get('cloudLinks') or row.get('cloud_links') or []
    raw_url = row.get('url') or row.get('shareurl') or row.get('link') or ''
    if cloud_only and not _cloud(raw_url, secrets)[0]:
        return None
    links, drive = _links(([raw_url] + values) if isinstance(values, list) else [raw_url], description, secrets)
    url = _public(raw_url, secrets) or (links[0] if links else '')
    if not url:
        return None
    images = row.get('images') if isinstance(row.get('images'), list) else []
    image = row.get('poster_url') or row.get('image') or (images[0] if images else '')
    tags = row.get('tags') if isinstance(row.get('tags'), list) else []
    return {'title': _text(title, secrets, 300), 'description': description, 'url': url,
            'pub_date': _text(row.get('pubDate') or row.get('pub_date') or row.get('datetime')
                              or row.get('time') or '', secrets, 200),
            'poster_url': _public(image, secrets), 'tags': [_text(tag, secrets, 100) for tag in tags[:100]],
            'cloud_links': links, 'cloud_type': drive}


def _cloudsaver(session, base, source, keyword, token):
    token = _auth_token(session, base, source)
    try:
        result = _request(session, base, '/api/search', token=token,
                          params={'keyword': keyword, 'lastMessageId': ''})
    except DiscoveryError as error:
        if error.code != 'auth_required':
            raise
        token = _auth_token(session, base, source, refresh=True)
        result = _request(session, base, '/api/search', token=token,
                          params={'keyword': keyword, 'lastMessageId': ''})
    if not isinstance(result, dict):
        raise _error('invalid_response')
    if result.get('success') is not True:
        raise _error('auth_required' if result.get('code') in (401, 403) else 'invalid_response')
    channels = result.get('data')
    if not isinstance(channels, list):
        raise _error('invalid_response')
    rows = []
    for channel in channels:
        if not isinstance(channel, dict):
            raise _error('invalid_response')
        # Older CloudSaver wraps source items in channel ``list`` values;
        # newer deployments can return source items directly.
        if isinstance(channel.get('list'), list):
            rows.extend(channel['list'])
        elif any(key in channel for key in ('cloudLinks', 'cloud_links', 'url', 'link', 'title')):
            rows.append(channel)
        else:
            raise _error('invalid_response')
    return rows, token


def _pansou_payload(result):
    if not isinstance(result, dict):
        raise _error('invalid_response')
    if result.get('code', 0) != 0:
        raise _error('auth_required' if result.get('code') in (401, 403) else 'invalid_response')
    data = result.get('data', result)
    merged = data.get('merged_by_type') if isinstance(data, dict) else None
    if not isinstance(merged, dict) or not all(isinstance(value, list) for value in merged.values()):
        raise _error('invalid_response')
    return [row for values in merged.values() for row in values]


def _pansousuo_payload(result):
    if not isinstance(result, dict):
        raise _error('invalid_response')
    data = result.get('data', result)
    if not isinstance(data, dict):
        raise _error('invalid_response')
    rows = data.get('items')
    if not isinstance(rows, list):
        raise _error('invalid_response')
    normalized = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        url = row.get('share_url') or row.get('url') or row.get('link')
        if not isinstance(url, str) or not url.strip():
            continue
        access_code = row.get('access_code') or row.get('password') or ''
        if access_code and (not isinstance(access_code, str) or len(access_code) > 100
                            or any(ord(char) < 33 or ord(char) > 126 for char in access_code)):
            continue
        if access_code:
            parsed = urlsplit(url)
            query = parse_qsl(parsed.query, keep_blank_values=True)
            if not any(key.casefold() in {'pwd', 'password'} for key, _ in query):
                query.append(('pwd', access_code))
                url = urlunsplit((parsed.scheme, parsed.netloc, parsed.path,
                                  urlencode(query), parsed.fragment))
        normalized.append({
            'title': row.get('title') or row.get('name') or '',
            'description': row.get('description') or row.get('note') or row.get('content') or '',
            'url': url,
            'cloud_type': row.get('pan') or row.get('cloud_type') or '',
            'pub_date': row.get('pub_date') or row.get('datetime') or row.get('time') or '',
            'poster_url': row.get('poster_url') or row.get('image') or '',
            'tags': row.get('tags') if isinstance(row.get('tags'), list) else [],
            'cloud_links': [url],
        })
    page = data.get('page', result.get('page', 1))
    total_pages = data.get('totalPages', result.get('totalPages', 1))
    has_more = type(page) is int and type(total_pages) is int and total_pages > page
    return normalized, has_more, page + 1 if has_more else None


def _pansousuo_search(session, base, token, keyword, page):
    rows, has_more, next_page = [], False, None
    failures = []
    for pan in ('baidu', 'quark'):
        try:
            current, current_more, current_next = _pansousuo_payload(_request(
                session, base, '/api/search', token=token,
                params={'q': keyword, 'pan': pan, 'p': page}))
            rows.extend(current)
            has_more = has_more or current_more
            if current_next is not None:
                next_page = min(next_page, current_next) if next_page is not None else current_next
        except DiscoveryError as error:
            failures.append(error)
    if not rows and failures:
        raise failures[0]
    return rows, has_more, next_page


def _net_payload(result):
    if isinstance(result, dict):
        if result.get('code', 0) != 0 or result.get('success', True) is False:
            raise _error('auth_required' if result.get('code') in (401, 403) else 'invalid_response')
        result = result.get('data')
    if not isinstance(result, list):
        raise _error('invalid_response')
    return result


def search(source, keyword, *, page=1):
    if not isinstance(keyword, str) or not keyword.strip() or len(keyword) > 200:
        raise DiscoveryError('搜索词长度为 1–200 字', code='invalid_keyword')
    if type(page) is not int or not 1 <= page <= 1000:
        raise DiscoveryError('页码必须是 1–1000 的整数', code='invalid_page')
    kind, base, token, proxy = _source(source)
    if page != 1 and kind != 'pansousuo':
        raise DiscoveryError('该服务暂不支持后续页查询', code='unsupported_page')
    secrets = [source.get('_password', ''), token]
    with requests.Session() as session:
        session.trust_env = False
        if proxy:
            session.proxies.update({'http': proxy, 'https': proxy})
        if kind == 'cloudsaver':
            rows, active_token = _cloudsaver(session, base, source, keyword.strip(), token)
            secrets.append(active_token)
        elif kind == 'pansou':
            rows = _pansou_payload(_request(session, base, '/api/search', token=token,
                params={'kw': keyword.strip(), 'cloud_types': PAN_TYPES, 'res': 'merge', 'refresh': 'false'}))
        elif kind == 'pansousuo':
            rows, has_more, next_page = _pansousuo_search(
                session, base, token, keyword.strip(), page)
        else:
            rows = _net_payload(_request(session, base, '/task_suggestions', token=token,
                                        params={'q': keyword.strip(), 'd': '0'}))
    if kind != 'pansousuo':
        has_more, next_page = False, None
    items, seen = [], set()
    for row in rows:
        item = _item(row, secrets, cloud_only=kind in {'pansou', 'pansousuo'})
        if item is None:
            continue
        if kind == 'pansousuo' and item.get('cloud_type') not in {'baidu', 'quark'}:
            continue
        key = _candidate_key(item['url'])
        if key in seen:
            continue
        seen.add(key)
        item.update(source_id=source.get('id', ''), source_name=source.get('name', ''))
        items.append(item)
        if len(items) == MAX_ITEMS:
            break
    return {'source_id': source.get('id', ''), 'source_name': source.get('name', ''),
            'keyword': keyword.strip(), 'page': page, 'items': items,
            'has_more': has_more, 'next_page': next_page, 'blocked': False}


def probe(source):
    """Authenticate CloudSaver or use a health/empty query with no resource term."""
    kind, base, token, proxy = _source(source)
    with requests.Session() as session:
        session.trust_env = False
        if proxy:
            session.proxies.update({'http': proxy, 'https': proxy})
        if kind == 'cloudsaver':
            _login(session, base, source)
        elif kind == 'pansou':
            result = _request(session, base, '/api/health', token=token)
            if not isinstance(result, dict) or result.get('status') != 'ok':
                raise _error('invalid_response')
            if result.get('auth_enabled') is True and not token:
                raise _error('auth_required')
        elif kind == 'pansousuo':
            _pansousuo_payload(_request(session, base, '/api/search', token=token,
                                        params={'q': '', 'p': 1}))
        else:
            _net_payload(_request(session, base, '/task_suggestions', token=token, params={'q': '', 'd': '0'}))
    return {'source_id': source.get('id', ''), 'source_name': source.get('name', ''),
            'status': 'available', 'url': base, 'content_type': 'json'}
