"""Private follow-up boundary for the bundled engine; never performs transfers.

Only allowlisted file metadata leaves this module. Upstream adapter convenience
methods have unbounded loops (and Baidu's token helper conflates network errors
with expiration), so listing uses their individual page request primitives.
"""
import copy
import hashlib
import json
import math
import os
import re
import threading
from time import monotonic
from contextlib import nullcontext
from functools import wraps
from urllib.parse import parse_qs, urlsplit


MAX_ITEMS = 10000
MAX_REQUESTS = 300
MAX_DEPTH = 32
PAGE_SIZE = 200
_INVALID_SHARE_MESSAGES = ('分享已取消', '分享已失效', '分享已过期', '分享链接已失效',
                           '分享链接已过期', '分享不存在', '分享已被取消', '分享文件已被删除')

# A single ordinary show folder has historically been unwrapped for source
# matching (for example ``Show/E01.mkv`` becomes ``E01.mkv``).  Season and
# bonus folders carry meaning, so retaining them prevents a cross-season or
# extras file from becoming an apparently flat episode.
_SEASON_FOLDER = re.compile(r'(?i)^(?:S\d{1,3}|Season[ ._-]*\d{1,3}|第\d{1,3}季)$')
_EXTRAS_FOLDER = re.compile(
    r'(?i)^(?:预告|花絮|特辑|彩蛋|番外|幕后|trailer|teaser|sample|extras?|bonus|specials?|ova|sp)'
    r'(?:[ ._-].*)?$')


def _unwrap_outer_folder(name):
    return (isinstance(name, str) and bool(name)
            and not _SEASON_FOLDER.fullmatch(name)
            and not _EXTRAS_FOLDER.fullmatch(name))


def _failure(message, status):
    return {'success': False, 'message': message, 'data': {'complete': False}}, status


def _ok(data):
    return {'success': True, 'data': data}, 200


def _path(value):
    if (not isinstance(value, str) or not value.startswith('/') or '\x00' in value
            or '\\' in value or any(p in ('.', '..') for p in value.split('/'))):
        raise ValueError('Invalid path')
    return re.sub('/+', '/', value).rstrip('/') or '/'


def _baidu_share_parent_matches(expected, actual):
    """Accept Baidu's synthetic sharelink owner prefix in child paths.

    The share listing endpoint can return ``/sharelink0-<id>/...`` even when
    the requested directory uses ``/sharelink<uk>-<id>/...``.  The remaining
    path components still identify the same directory.  Keep this narrow to
    sharelink paths so ordinary destination listings retain exact identity
    checks.
    """
    if not isinstance(expected, str) or not isinstance(actual, str):
        return False
    prefix = re.compile(r'^/sharelink\d+-')
    return bool(prefix.match(expected) and prefix.match(actual)
                and prefix.sub('/sharelink-', expected) == prefix.sub('/sharelink-', actual))


def _drive(url):
    if not isinstance(url, str) or not url or len(url) > 8192 or '\x00' in url:
        return None
    try:
        parsed = urlsplit(url)
        if parsed.scheme != 'https' or parsed.username or parsed.password or parsed.port:
            return None
        return {'pan.quark.cn': 'quark', 'pan.baidu.com': 'baidu'}.get(parsed.hostname)
    except ValueError:
        return None


def _account(env, name):
    # The upstream resolver falls back to the default account if a name goes
    # missing; validation and resolution must observe the same configuration.
    with env.get('_config_lock', nullcontext()):
        return _account_locked(env, name)


def _account_locked(env, name):
    if not isinstance(name, str) or not name or name == 'auto':
        return None, None, _failure('Specify an exact account name', 400)
    config = env.get('config_data')
    accounts = config.get('accounts') if isinstance(config, dict) else None
    if not isinstance(accounts, list):
        return None, None, _failure('Account configuration unavailable', 502)
    matches = [a for a in accounts if isinstance(a, dict) and a.get('name') == name]
    if not matches:
        return None, None, _failure('Account not found', 404)
    if len(matches) != 1:
        return None, None, _failure('Account name is ambiguous', 409)
    account = matches[0]
    if not account.get('enabled', True):
        return None, None, _failure('Account disabled', 409)
    drive = account.get('drive_type', 'quark')
    if drive not in ('quark', 'baidu'):
        return None, None, _failure('Unsupported drive type', 400)
    try:
        adapter, resolved = env['get_account_by_name'](name)
        if adapter is not None and resolved == drive:
            return adapter, drive, None
    except Exception:
        pass
    return None, drive, _failure('Account adapter unavailable', 502)


class _RemoteError(Exception):
    def __init__(self, invalid=False):
        self.invalid = invalid


def _check(info, drive, source=False):
    if not isinstance(info, dict):
        raise _RemoteError()
    code = info.get('errno') if drive == 'baidu' else info.get('code')
    status = info.get('status', 200)
    if code == 0 and not isinstance(code, bool) and status == 200:
        return info
    # Never use exception text or a generic "失效" substring: cookie/session
    # expiration and transport failures are not proof of share invalidation.
    invalid = False
    if source and status not in (401, 403, 429, 500, 502, 503, 504):
        if drive == 'baidu':
            invalid = code in (-1, -9, 105)
        else:
            message = info.get('message')
            invalid = isinstance(message, str) and any(text in message for text in _INVALID_SHARE_MESSAGES)
    raise _RemoteError(invalid)


def _entry(raw, baidu=False):
    if not isinstance(raw, dict):
        raise ValueError('Malformed entry')
    fid = raw.get('path') if baidu else raw.get('fid')
    name = raw.get('server_filename') if baidu else raw.get('file_name')
    if baidu and not name and isinstance(fid, str):
        name = fid.rsplit('/', 1)[-1]
    if (not isinstance(fid, (str, int)) or isinstance(fid, bool) or not str(fid)
            or not isinstance(name, str) or not name or name in ('.', '..')
            or any(c in name for c in ('/', '\\', '\x00'))):
        raise ValueError('Malformed entry')
    if baidu:
        _path(fid)
    folder = raw.get('isdir') if baidu else raw.get('dir', raw.get('file_type') == 0)
    if folder not in (True, False, 0, 1):
        raise ValueError('Malformed entry')
    size = raw.get('size', 0)
    if not isinstance(size, (int, float)) or isinstance(size, bool) or not math.isfinite(size) or size < 0:
        size = 0
    return {'fid': str(fid), 'name': name, 'size': size}, bool(folder)


class _Listing:
    def __init__(self, adapter, drive, share=None, *, max_requests=None, max_items=None,
                 max_depth=None, deadline=None, parse_entry=_entry):
        self.adapter, self.drive, self.share = adapter, drive, share
        self.max_requests = MAX_REQUESTS if max_requests is None else max_requests
        self.max_items = MAX_ITEMS if max_items is None else max_items
        self.max_depth = MAX_DEPTH if max_depth is None else max_depth
        self.deadline = deadline
        self.parse_entry = parse_entry
        self.share_metadata = {}
        self.requests = 0
        self.entries = 0
        self.complete = True
        self.seen = set()

    def directory(self, fid):
        entries, seen, names, count = [], set(), set(), 0
        for page in range(1, self.max_requests + 1):
            if (self.requests >= self.max_requests or self.entries >= self.max_items
                    or (self.deadline is not None and monotonic() >= self.deadline)):
                self.complete = False
                break
            self.requests += 1
            http_status = 200
            if self.drive == 'quark':
                params = {'pr': 'ucpro', 'fr': 'pc', 'pdir_fid': fid, '_page': page,
                          '_size': str(PAGE_SIZE), '_fetch_total': '1',
                          '_sort': 'file_type:asc,updated_at:desc'}
                endpoint = 'file/sort'
                if self.share:
                    params.update(pwd_id=self.share['pwd_id'], stoken=self.share['stoken'],
                                  _fetch_share=1, fetch_share_full_path=0)
                    endpoint = 'share/sharepage/detail'
                response = self.adapter._send_request(
                    'GET', self.adapter.BASE_URL + '/1/clouddrive/' + endpoint,
                    params=params, timeout=20)
                info = response.json()
                http_status = getattr(response, 'status_code', 200)
            elif self.share:
                info = self.adapter._api_list_shared_paths(
                    fid, self.share['uk'], self.share['shareid'], page=page, size=PAGE_SIZE)
            else:
                info = self.adapter._request('POST', 'https://pan.baidu.com/api/list', params={
                    'clienttype': '0', 'web': '1', 'channel': 'chunlei', 'order': 'name',
                    'desc': '0', 'num': str(PAGE_SIZE), 'page': str(page), 'dir': fid}).json()
            if self.share and self.deadline is not None:
                issue = _probe_error(info, self.drive, http_status)
                if issue:
                    raise _RemoteError(invalid=issue == 'invalid')
            info = _check(info, self.drive, bool(self.share))
            if self.drive == 'quark' and self.share and self.requests == 1:
                meta = info.get('data', {}).get('share')
                if isinstance(meta, dict):
                    self.share_metadata = meta
            rows = info.get('list') if self.drive == 'baidu' else info.get('data', {}).get('list')
            if not isinstance(rows, list) or len(rows) > PAGE_SIZE:
                raise _RemoteError()
            for raw in rows:
                if self.entries >= self.max_items:
                    self.complete = False
                    return entries
                entry, folder = self.parse_entry(raw, self.drive == 'baidu')
                if self.drive == 'baidu':
                    expected = fid.rstrip('/') + '/' + entry['name']
                    if entry['fid'] != expected:
                        actual_parent, actual_name = entry['fid'].rsplit('/', 1)
                        if not (self.share and actual_name == entry['name']
                                and _baidu_share_parent_matches(fid.rstrip('/'), actual_parent)):
                            raise _RemoteError()
                if entry['fid'] in seen or entry['name'] in names:
                    raise _RemoteError()
                seen.add(entry['fid'])
                names.add(entry['name'])
                entries.append((entry, folder))
                self.entries += 1
            count += len(rows)
            metadata = info.get('metadata', {})
            total = metadata.get('_total') if isinstance(metadata, dict) else None
            if total is not None and (not isinstance(total, int) or isinstance(total, bool) or total < count):
                raise _RemoteError()
            # Quark's share endpoint reports ``metadata._total`` for the
            # whole shared tree on some links.  A selected child directory
            # can therefore return six entries with ``_total`` seven even
            # though its first page is complete.  A nonempty page shorter
            # than the requested provider page size is the reliable boundary
            # for that endpoint.  Keep the strict total check for ordinary
            # listings, and still reject an empty first page that advertises
            # content.
            if (total == count or
                    (self.drive == 'quark' and self.share and rows and len(rows) < PAGE_SIZE) or
                    (total is None and len(rows) < PAGE_SIZE)):
                return entries
            if not rows:
                self.complete = False
                return entries
        self.complete = False
        return entries

    def walk(self, fid, path, depth=0, initial=None):
        files = []
        if depth > self.max_depth or str(fid) in self.seen:
            self.complete = False
            return files
        self.seen.add(str(fid))
        try:
            entries = self.directory(fid) if initial is None else initial
            for entry, folder in entries:
                namepath = path.rstrip('/') + '/' + entry['name'] if path else entry['name']
                if folder:
                    files.extend(self.walk(entry['fid'], namepath, depth + 1))
                else:
                    files.append({**entry, 'path': namepath})
        except Exception:
            self.complete = False
        return files


def snapshot_response(env, account_name, savepath, *, registration=False):
    try:
        path = _path(savepath)
    except ValueError:
        return _failure('Invalid destination path', 400)
    adapter, drive, error = _account(env, account_name)
    if error:
        return error
    try:
        if registration and path != '/':
            from .cas_incremental_transfer import _owned
            snapshot = _owned(adapter, {'drive': drive, 'path': path})
            if snapshot['folder_id'] is None:
                snapshot['confirmed_absent'] = True
        else:
            snapshot = destination_snapshot(adapter, drive, path)
        return _ok({**snapshot, 'account_name': account_name, 'drive_type': drive})
    except Exception:
        return _failure('Destination unavailable', 502)


def destination_snapshot(adapter, drive, path):
    if drive == 'baidu':
        fid = path
    elif path == '/':
        fid = '0'
    else:
        resolved = adapter.get_fids([path])
        if (not isinstance(resolved, list) or len(resolved) != 1 or not isinstance(resolved[0], dict)
                or resolved[0].get('file_path') != path or not resolved[0].get('fid')
                or resolved[0].get('file') is True or resolved[0].get('file_type') == 1):
            raise ValueError('Destination unavailable')
        fid = str(resolved[0]['fid'])
    listing = _Listing(adapter, drive)
    files = listing.walk(fid, path)
    if drive == 'baidu' and path != '/' and not files and listing.complete:
        parent = path.rsplit('/', 1)[0] or '/'
        entries = listing.directory(parent)
        if not any(folder and entry['fid'] == path for entry, folder in entries):
            listing.complete = False
    return {'complete': listing.complete, 'files': files, 'folder_id': str(fid)}


def _probe_error(info, drive, http_status=200):
    """Classify read evidence conservatively; never return a provider message."""
    if not isinstance(info, dict):
        return 'unavailable'
    status = info.get('status', http_status)
    if any(value in (429, 500, 502, 503, 504) for value in (status, http_status)):
        return 'unavailable'
    codes = [info[key] for key in ('errno', 'error_code', 'code') if key in info]
    message = ' '.join(str(info.get(key) or '') for key in ('message', 'errmsg', 'error_msg', 'error')).strip()
    if 401 in (http_status, status) or (drive == 'baidu' and -6 in codes) or any(
            word in message for word in ('未登录', '请先登录', '登录失效', '登录过期')):
        return 'auth_required'
    if (drive == 'baidu' and any(code in (-62, -65) for code in codes)) or '验证码' in message:
        return 'unavailable'
    if (drive == 'baidu' and any(code in (4, 200025) for code in codes)) or re.search(
            r'(?:提取码|访问码|密码)(?:不正确|错误|无效|有误)|(?:需要|请输入)(?:提取码|访问码|密码)', message):
        return 'access_denied'
    if 403 in (http_status, status):
        return 'unavailable'
    if (drive == 'baidu' and any(code in (105, 145) for code in codes)) or any(word in message for word in _INVALID_SHARE_MESSAGES):
        return 'invalid'
    if (not codes or any(type(code) is not int or code != 0 for code in codes)
            or info.get('success') is False or info.get('error')
            or re.search(r'错误|失败|拒绝|未授权|\b(?:error|failed|denied|invalid)\b', message, re.I)):
        return 'unavailable'
    return None if http_status == 200 and status == 200 else 'unavailable'


def _quark_directories(fragment):
    route = fragment.strip('/')
    if route in ('', 'list/share'):
        return ['0']
    parts = route.split('/')
    if parts[:2] != ['list', 'share'] or not all(
            re.fullmatch(r'[\w]{32}(?:-.*)?', part) for part in parts[2:]):
        raise ValueError('Invalid selected share directory')
    return ['0', *(part.split('-', 1)[0] for part in parts[2:])]


def _quark_share_token(adapter, share_id, passcode):
    endpoint = adapter.BASE_URL + '/1/clouddrive/share/sharepage/'
    response = adapter._send_request('POST', endpoint + 'token', params={'pr': 'ucpro', 'fr': 'pc'},
                                     json={'pwd_id': share_id, 'passcode': passcode}, timeout=8)
    info = response.json()
    if isinstance(info, dict) and info.get('status') == 200 and 'code' not in info:
        info = {**info, 'code': 0}
    error = _probe_error(info, 'quark', response.status_code)
    if error:
        return None, error
    token = info.get('data', {}).get('stoken')
    if not isinstance(token, str) or not token:
        return None, 'unavailable'
    return token, None


def _quark_source_status(adapter, share_id, passcode, fragment):
    directory = _quark_directories(fragment)[-1]
    token, error = _quark_share_token(adapter, share_id, passcode)
    if error:
        return error
    endpoint = adapter.BASE_URL + '/1/clouddrive/share/sharepage/'
    # Execution opens a sole outer folder once before matching files. Request
    # two entries to distinguish that case from a page of a larger directory.
    for depth in range(2):
        params = {'pr': 'ucpro', 'fr': 'pc', 'pwd_id': share_id, 'stoken': token, 'pdir_fid': directory,
                  '_page': 1, '_size': 2, '_fetch_share': 1, '_fetch_total': 1}
        response = adapter._send_request('GET', endpoint + 'detail', params=params, timeout=8)
        info = response.json()
        error = _probe_error(info, 'quark', response.status_code)
        if error:
            return error
        rows = info.get('data', {}).get('list')
        if not isinstance(rows, list):
            return 'unavailable'
        entries = [_entry(row) for row in rows]
        if not entries:
            return 'empty' if info.get('metadata', {}).get('_total', 0) == 0 else 'unavailable'
        if depth or len(entries) > 1 or not entries[0][1]:
            return 'available'
        directory = entries[0][0]['fid']


def _baidu_share_root(adapter, share_id, passcode):
    from .cas_share_bridge import _baidu_share_meta

    url = 'https://pan.baidu.com/s/' + share_id
    if passcode:
        error = _probe_error(adapter._api_access_shared(url, passcode), 'baidu')
        if error:
            return None, [], error
    try:
        info = _baidu_share_meta(adapter, url)
    except ValueError:
        info = {}
    codes = info if any(key in info for key in ('code', 'error_code', 'errno')) else {**info, 'errno': 0}
    error = _probe_error(codes, 'baidu')
    if error:
        return None, [], error
    rows = info.get('file_list')
    if isinstance(rows, dict):
        rows = rows.get('list')
    owner, share = info.get('share_uk') or info.get('uk'), info.get('shareid')
    if not owner or not share or not isinstance(rows, list):
        if not passcode:
            return None, [], _probe_error(adapter._api_access_shared(url, ''), 'baidu') or 'unavailable'
        return None, [], 'unavailable'
    return info, rows, None


def _baidu_source_status(adapter, share_id, passcode, fragment):
    info, rows, error = _baidu_share_root(adapter, share_id, passcode)
    if error:
        return error
    owner, share = info.get('share_uk') or info.get('uk'), info['shareid']

    def read_folder(path):
        info = adapter._api_list_shared_paths(path, owner, share, page=1, size=2)
        error = _probe_error(info, 'baidu')
        if error:
            return None, error
        children = info.get('list')
        return (children, None) if isinstance(children, list) else (None, 'unavailable')

    entries = [_entry(row, True) for row in rows]
    route = fragment.strip('/')
    folder = None
    if route.startswith('list/path='):
        values = parse_qs(route[len('list/'):]).get('path', [])
        if len(values) != 1:
            return 'unavailable'
        target = _path(values[0])
        if target != '/':
            if not any(is_dir and (target == e['fid'] or target.startswith(e['fid'].rstrip('/') + '/'))
                       for e, is_dir in entries):
                return 'unavailable'
            folder = target
    elif match := re.fullmatch(r'list/share/(\d+)', route):
        folder = next((e['fid'] for (e, is_dir), row in zip(entries, rows)
                       if is_dir and str(row.get('fs_id')) == match[1]), None)
        if not folder:
            # Reuse the engine's ID resolver. A bounded miss cannot prove that
            # the selected folder was deleted and must never fall back to root.
            folder, _ = adapter._bfs_share_tree(rows, owner, share, info.get('bdstoken', ''),
                                                match[1], max_requests=5)
            if not folder:
                return 'unavailable'
            folder = _path(folder)
    elif route not in ('', 'list/share'):
        return 'unavailable'
    if folder:
        rows, error = read_folder(folder)
        if error:
            return error
        entries = [_entry(row, True) for row in rows]
    if len(entries) == 1 and entries[0][1]:
        rows, error = read_folder(entries[0][0]['fid'])
        if error:
            return error
        entries = [_entry(row, True) for row in rows]
    return 'available' if entries else 'empty'


def _share_parts(url):
    drive = _drive(url)
    if not drive:
        return None, 'unavailable'
    parsed = urlsplit(url)
    match = re.fullmatch(r'/s/([A-Za-z0-9_-]+)/?', parsed.path)
    if not match:
        return None, 'unavailable'
    query = parse_qs(parsed.query, keep_blank_values=True)
    codes = query.get('pwd', []) + query.get('password', [])
    fragment = parsed.fragment
    if drive == 'baidu' and re.fullmatch(r'[A-Za-z0-9]{4}', fragment):
        codes.append(fragment)
        fragment = ''
    if len(set(codes)) > 1:
        return None, 'access_denied'
    return (drive, match[1], codes[0] if codes else '', fragment), None


def source_status_response(env, payload):
    if (not isinstance(payload, dict) or set(payload) != {'account_name', 'shareurl'}
            or not isinstance(payload['account_name'], str)):
        return _failure('Invalid source status request', 400)
    parts, issue = _share_parts(payload['shareurl'])
    if issue:
        return _ok({'state': issue})
    drive, share_id, passcode, fragment = parts
    adapter, resolved, error = _account(env, payload['account_name'])
    if error:
        return _ok({'state': 'auth_required' if error[1] in (400, 404, 409) else 'unavailable'})
    if drive != resolved:
        return _ok({'state': 'unavailable'})
    try:
        probe = _quark_source_status if drive == 'quark' else _baidu_source_status
        state = probe(adapter, share_id, passcode, fragment)
    except Exception:
        state = 'unavailable'
    return _ok({'state': state})


def source_response(env, account_name, shareurl):
    unavailable = {'state': 'unavailable', 'complete': False, 'files': []}
    adapter, drive, error = _account(env, account_name)
    if error:
        return _ok(unavailable)
    if _drive(shareurl) != drive:
        return _ok(unavailable)
    try:
        pwd_id, passcode, fid, _ = adapter.extract_url(shareurl)
        if not pwd_id:
            return _ok(unavailable)
        if drive == 'quark':
            info = adapter.get_stoken(pwd_id, passcode)
            # Some legacy Quark success responses provide status but omit code.
            if isinstance(info, dict) and info.get('status') == 200 and 'code' not in info:
                info = {**info, 'code': 0}
            info = _check(info, drive, True)
            stoken = info.get('data', {}).get('stoken')
            if not isinstance(stoken, str) or not stoken:
                return _ok(unavailable)
            share = {'pwd_id': pwd_id, 'stoken': stoken}
        else:
            url = 'https://pan.baidu.com/s/' + pwd_id
            _check(adapter._api_access_shared(url, passcode), drive, True)
            metadata = adapter._api_shared_paths(url)
            rows = metadata.get('file_list') if isinstance(metadata, dict) else None
            if isinstance(rows, dict):
                rows = rows.get('list')
            if not isinstance(rows, list) or not rows:
                return _ok(unavailable)
            share = {'uk': metadata.get('share_uk') or metadata.get('uk'),
                     'shareid': metadata.get('shareid')}
            if not share['uk'] or not share['shareid']:
                return _ok(unavailable)
            if fid in ('', '0', '/'):
                first, _ = _entry(rows[0], True)
                fid = first['fid'].rsplit('/', 1)[0] or '/'
            else:
                fid = _path(str(fid))  # unsafe BFS/id fallback is intentionally refused
        listing = _Listing(adapter, drive, share)
        entries = listing.directory(fid)
        # Match upstream's one-level ordinary-show outer-folder unwrapping
        # before regex filtering.  A season/bonus outer folder is semantic and
        # must stay in every relative path returned to follow-up matching.
        if (listing.complete and len(entries) == 1 and entries[0][1]
                and _unwrap_outer_folder(entries[0][0]['name'])):
            listing.seen.add(str(fid))
            fid = entries[0][0]['fid']
            entries = listing.directory(fid)
        files = listing.walk(fid, '', initial=entries)
        return _ok({'state': 'available', 'complete': listing.complete, 'files': files})
    except _RemoteError as error:
        return _ok({'state': 'invalid' if error.invalid else 'unavailable',
                    'complete': False, 'files': []})
    except Exception:
        return _ok(unavailable)


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _busy(env):
    with env.get('_run_procs_lock', nullcontext()):
        for value in env.get('_run_procs', {}).values():
            process = value.get('process') if isinstance(value, dict) else None
            if process is not None and process.poll() is None:
                return True
    return False


class _ExecutionStream:
    """Retain execution ownership until iteration or explicit close finishes.

    WSGI may close a never-started iterable, or close it from another thread.
    A generator's finally alone cannot cover either of those ownership cases.
    """
    def __init__(self, iterable, execution_lock):
        self.iterable = iterable
        self.iterator = iter(iterable)
        self.execution_lock = execution_lock
        self.close_lock = threading.Lock()
        self.closed = False

    def __iter__(self):
        return self

    def __next__(self):
        try:
            return next(self.iterator)
        except BaseException:
            self.close()
            raise

    def close(self):
        with self.close_lock:
            if self.closed:
                return
            self.closed = True
        try:
            close = getattr(self.iterable, 'close', None)
            if close is not None:
                close()
        finally:
            self.execution_lock.release()


def _install_execution_guard(app, env, jsonify):
    # Lock order is execution -> upstream config -> process registry. Wrapping
    # before export closes the gap before upstream registers a child process.
    execution_lock = env.setdefault('_binding_followup_execution_lock', threading.Lock())
    original = env.get('run_python')
    if callable(original) and not getattr(original, '_binding_followup_guard', False):
        def scheduled_record():
            try:
                from film_share.engine_run_store import EngineRunStore
                path = os.environ.get('BINDING_REGISTRATION_DB')
                with env.get('_config_lock', nullcontext()):
                    config = env.get('_reload_config_data', lambda: env.get('config_data'))()
                tasks = config.get('tasklist', []) if isinstance(config, dict) else []
                if not path or not isinstance(tasks, list):
                    return None, None
                return EngineRunStore(path), tasks
            except (OSError, ValueError, TypeError):
                return None, None

        @wraps(original)
        def scheduled(*args, **kwargs):
            with execution_lock:
                store, tasks = scheduled_record()
                run_id = None
                if store is not None:
                    try:
                        run_id = store.start(task_count=len(tasks), task_context=tasks)
                    except (OSError, ValueError, TypeError):
                        run_id = None
                try:
                    result = original(*args, **kwargs)
                    if store is not None and run_id is not None:
                        store.finish(run_id, 'unknown', '定时任务已结束，逐任务输出未纳入主记录',
                                     phase='reconcile', error_code='scheduled_output_unavailable',
                                     retryable=True, next_action='核对网盘实际新增内容后再决定是否重试')
                    return result
                except Exception as error:
                    if store is not None and run_id is not None:
                        store.finish(run_id, 'unknown', '定时执行异常，请核对网盘和运行状态',
                                     phase='reconcile', error_code='scheduled_execution_error',
                                     retryable=True, next_action='核对网盘和运行状态后再决定是否重试')
                    raise
        scheduled._binding_followup_guard = True
        env['run_python'] = scheduled  # reload_tasks resolves this global later
        scheduler = env.get('scheduler')
        if scheduler is not None and hasattr(scheduler, 'get_jobs'):
            for job in scheduler.get_jobs():
                if job.func is original:
                    scheduler.modify_job(job.id, func=scheduled)

    views = getattr(app, 'view_functions', {})
    manual = views.get('run_script_now')
    if callable(manual) and not getattr(manual, '_binding_followup_guard', False):
        @wraps(manual)
        def run_manual(*args, **kwargs):
            if not execution_lock.acquire(blocking=False):
                payload, status = _failure('Engine execution is running', 409)
                return jsonify(payload), status
            transferred = False
            try:
                response = manual(*args, **kwargs)
                if getattr(response, 'is_streamed', False):
                    response.response = _ExecutionStream(response.response, execution_lock)
                    transferred = True
                return response
            finally:
                if not transferred:
                    execution_lock.release()
        run_manual._binding_followup_guard = True
        views['run_script_now'] = run_manual


def task_response(env, payload):
    if not isinstance(payload, dict):
        return _failure('Expected complete task is required', 400)
    action, expected = payload.get('action'), payload.get('expected')
    batch = action in ('retire_registration', 'relocate_registration')
    if batch:
        indices = payload.get('indices')
        if (not isinstance(indices, list) or not indices or any(type(i) is not int or i < 0 for i in indices)
                or not isinstance(payload.get('snapshot'), str)):
            return _failure('Invalid registration task selection', 400)
        if action == 'relocate_registration':
            try:
                path = _path(payload.get('path'))
            except (ValueError, TypeError):
                return _failure('Invalid destination', 400)
            uids = payload.get('uids')
            if (not path or path == '/' or path != payload.get('path') or len(set(indices)) != len(indices)
                    or not isinstance(uids, list) or len(uids) != len(indices)
                    or not all(isinstance(u, str) and re.fullmatch('[a-f0-9-]{36}', u) for u in uids)):
                return _failure('Invalid destination', 400)
    elif not isinstance(expected, dict) or not expected:
        return _failure('Expected complete task is required', 400)
    if not batch and action not in ('remove', 'replace'):
        return _failure('Invalid action', 400)
    replacement = payload.get('replacement')
    if action == 'replace':
        if (not isinstance(replacement, dict)
                or set(replacement) not in ({'shareurl', 'pattern'}, {'shareurl', 'pattern', 'update_subdir'})
                or ('update_subdir' in replacement and replacement['update_subdir'] != '(?!)')
                or not isinstance(replacement['pattern'], str) or not replacement['pattern']
                or _drive(replacement['shareurl']) is None
                or _drive(replacement['shareurl']) != _drive(expected.get('shareurl'))):
            return _failure('Invalid replacement', 400)
        try:
            re.compile(replacement['pattern'])
        except re.error:
            return _failure('Invalid episode pattern', 400)
        if expected.get('replace') or expected.get('update_subdir_resave_mode'):
            return _failure('Task mode requires manual review', 409)
    execution_lock = env.setdefault('_binding_followup_execution_lock', threading.Lock())
    if not execution_lock.acquire(blocking=False):
        return _failure('Engine execution is running', 409)
    try:
        encoded = _canonical(expected)
        with env['_config_lock']:
            if _busy(env):
                return _failure('Engine execution is running', 409)
            current = env['_reload_config_data']()
            tasks = current.get('tasklist') if isinstance(current, dict) else None
            if not isinstance(tasks, list):
                return _failure('Task configuration unavailable', 502)
            matches = [i for i, task in enumerate(tasks) if isinstance(task, dict) and _canonical(task) == encoded]
            if not batch and len(matches) != 1:
                return _failure('Task changed or is ambiguous', 409)
            updated = copy.deepcopy(current)
            if batch:
                version = hashlib.sha256(_canonical([current.get('accounts'), tasks]).encode()).hexdigest()
                if version != payload['snapshot'] or max(indices) >= len(tasks):
                    return _failure('Registration task configuration changed', 409)
                if action == 'retire_registration':
                    retired = set(indices)
                    updated['tasklist'] = [t for i, t in enumerate(updated['tasklist']) if i not in retired]
                else:
                    for index, uid in zip(indices, uids):
                        updated['tasklist'][index].update(savepath=path, task_uid=uid)
            else:
                index = matches[0]
                if action == 'remove':
                    updated['tasklist'].pop(index)
                else:
                    updated['tasklist'][index].update(replacement)
                    updated['tasklist'][index].pop('shareurl_ban', None)
            if env['_save_config_to_db'](updated) is not True:
                return _failure('Task persistence failed; reconcile before retry', 502)
            if batch:
                persisted = env['_reload_config_data']()
                if not isinstance(persisted, dict) or persisted.get('tasklist') != updated['tasklist']:
                    return _failure('Task retirement was not confirmed in storage', 502)
            env['config_data'] = updated
        return _ok({'action': action})
    except Exception:
        return _failure('Task mutation unavailable; reconcile before retry', 502)
    finally:
        execution_lock.release()


def register_routes(app, env):
    from flask import jsonify, request
    from .cas_registration_source import registration_source

    _install_execution_guard(app, env, jsonify)

    def dispatch(callback):
        try:
            authenticated = bool(env['is_login']())
        except Exception:
            authenticated = False
        payload, status = callback() if authenticated else _failure('Authentication required', 401)
        return jsonify(payload), status

    def snapshot():
        return dispatch(lambda: snapshot_response(env, request.args.get('account_name', ''),
                                                  request.args.get('savepath', ''),
                                                  registration=request.args.get('registration') == '1'))

    def source():
        def read():
            payload = request.get_json(silent=True)
            if not isinstance(payload, dict):
                return _failure('Invalid source request', 400)
            return source_response(env, payload.get('account_name'), payload.get('shareurl'))
        return dispatch(read)

    def task():
        return dispatch(lambda: task_response(env, request.get_json(silent=True)))

    def source_status():
        return dispatch(lambda: source_status_response(env, request.get_json(silent=True)))

    def read_registration_source():
        return dispatch(lambda: registration_source(env, request.get_json(silent=True)))

    app.add_url_rule('/api/binding/followup/snapshot', 'binding_followup_snapshot', snapshot, methods=['GET'])
    app.add_url_rule('/api/binding/followup/source', 'binding_followup_source', source, methods=['POST'])
    app.add_url_rule('/api/binding/followup/source-status', 'binding_followup_source_status', source_status, methods=['POST'])
    app.add_url_rule('/api/binding/followup/registration-source', 'binding_registration_source', read_registration_source, methods=['POST'])
    app.add_url_rule('/api/binding/followup/task', 'binding_followup_task', task, methods=['POST'])
