"""Exact-account owned folder shares, durable creation and read-back validation.

Request shapes are based on the original client implementations:
https://github.com/ihmily/QuarkPanTool/blob/main/quark.py
https://github.com/PeterDing/BaiduPCS-Py/blob/master/baidupcs_py/baidupcs/pcs.py
These private web APIs can change. Missing ownership/identity evidence fails closed.
"""
import hashlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
import threading
from contextlib import closing
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from .cas_followup_bridge import (_account, _busy, _check, _drive, _failure, _Listing,
                                 _ok, _path, _RemoteError, PAGE_SIZE, MAX_REQUESTS, source_response)

# Keep catalog share discovery bounded independently of directory recursion.
MAX_SHARE_RECORDS = 300


class _ShareReadError(Exception):
    def __init__(self, reason_code):
        self.reason_code = reason_code


def _state(state, **values):
    return _ok({'state': state, **values})


def _url(value, drive):
    if _drive(value) != drive:
        raise ValueError('Invalid share')
    parsed = urlsplit(value)
    if (not parsed.path.startswith('/s/') or not parsed.path[3:] or '/' in parsed.path[3:]
            or parsed.fragment):
        raise ValueError('Invalid share')
    return value


def _journal(env):
    supplied = env.get('_binding_share_db')
    if supplied is None:
        config = os.environ.get('CONFIG_PATH')
        if not config:
            raise ValueError('Persistent share journal unavailable')
        supplied = Path(config).parent / 'binding-shares.sqlite3'
    path = Path(supplied)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute('''CREATE TABLE IF NOT EXISTS owned_shares (
        target TEXT PRIMARY KEY, payload TEXT NOT NULL)''')
    db.commit()
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return db


def _save(db, target, value):
    with db:
        db.execute('INSERT INTO owned_shares VALUES (?,?) ON CONFLICT(target) DO UPDATE SET payload=excluded.payload',
                   (target, json.dumps(value, separators=(',', ':'))))


def _reserve(db, target):
    with db:
        db.execute('BEGIN IMMEDIATE')
        stored = db.execute('SELECT payload FROM owned_shares WHERE target=?', (target,)).fetchone()
        if stored:
            return json.loads(stored[0]), False
        record = {'state': 'unknown'}
        db.execute('INSERT INTO owned_shares VALUES (?,?)', (target, json.dumps(record)))
        return record, True


def _quark(adapter, endpoint, method='GET', body=None, source=False, **params):
    response = adapter._send_request(method, adapter.BASE_URL + '/1/clouddrive/' + endpoint,
                                    params={'pr': 'ucpro', 'fr': 'pc', **params},
                                    **({'json': body} if body is not None else {}), timeout=20)
    info = response.json()
    if (endpoint == 'task' and isinstance(info, dict) and info.get('code') == 41026
            and isinstance(info.get('data'), dict) and info['data'].get('status') == 3):
        # The task lookup succeeded and the provider explicitly rejected the share.
        return info
    if (endpoint == 'share/sharepage/token' and isinstance(info, dict)
            and info.get('status') == 200 and 'code' not in info):
        info = {**info, 'code': 0}
    return _check(info, 'quark', source=source)


def _baidu(adapter, endpoint, method='GET', body=None, source=False, **params):
    response = adapter._request(method, 'https://pan.baidu.com/' + endpoint, params=params,
                                **({'data': body} if body is not None else {}))
    return _check(response.json(), 'baidu', source=source)


def _folder(adapter, drive, path):
    if drive == 'quark':
        rows = _quark(adapter, 'file/info/path_list', 'POST',
                      {'file_path': [path], 'namespace': '0'}).get('data')
        if (not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict)
                or rows[0].get('file_path') != path or not rows[0].get('fid')):
            raise ValueError('Destination unavailable')
        return str(rows[0]['fid'])
    parent, name = path.rsplit('/', 1)
    parent = parent or '/'
    found = []
    for page in range(1, MAX_REQUESTS + 1):
        info = _baidu(adapter, 'api/list', 'POST', dir=parent, page=str(page), num=str(PAGE_SIZE),
                      order='name', desc='0', clienttype='0', web='1')
        rows = info.get('list')
        if not isinstance(rows, list) or len(rows) > PAGE_SIZE:
            raise ValueError('Invalid folder listing')
        found.extend(row for row in rows if isinstance(row, dict) and row.get('path') == path
                     and row.get('server_filename') == name and row.get('isdir') == 1)
        if len(rows) < PAGE_SIZE:
            if len(found) != 1 or not str(found[0].get('fs_id', '')).isdigit():
                raise ValueError('Destination unavailable')
            return str(found[0]['fs_id'])
    raise ValueError('Directory incomplete')


def _create(adapter, drive, fid, path, record, persist):
    # Persist before the only mutation. A crash here leaves an unknown outcome;
    # read-only reconciliation is possible, blind creation is never repeated.
    record.update(state='unknown')
    if drive == 'baidu':
        token = adapter._get_bdstoken()
        if not token:
            record['state'] = 'needs_review'
            persist()
            return
        record['passcode'] = ''.join(secrets.choice('abcdefghijklmnopqrstuvwxyz0123456789') for _ in range(4))
    persist()
    if drive == 'quark':
        info = _quark(adapter, 'share', 'POST', {'fid_list': [fid], 'title': path.rsplit('/', 1)[-1],
                                               'url_type': 1, 'expired_type': 1})
        task = info.get('data', {}).get('task_id')
        if isinstance(task, str) and task:
            record.update(state='pending', task_id=task)
            persist()
    else:
        info = _baidu(adapter, 'share/set', 'POST',
                      {'fid_list': json.dumps([int(fid)]), 'schannel': '4', 'channel_list': '[]',
                       'period': '0', 'pwd': record['passcode']},
                      channel='chunlei', clienttype='0', web='1', bdstoken=token)
        url = info.get('link') or info.get('shorturl')
        if isinstance(url, str):
            record.update(state='created', url=_with_code(_url(url, drive), record['passcode']))
            persist()


def _with_code(url, code):
    if not code:
        return url
    parsed = urlsplit(url)
    query = parse_qs(parsed.query)
    query['pwd'] = [code]
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(query, doseq=True), ''))


def _permanent_type(value):
    # Quark token expired_type=1 and Baidu record expiredType=1 both mean
    # permanent. Never infer permanence from a successful create request, a
    # distant expiry timestamp, or an absent field.
    return (type(value) is int and value == 1) or value == '1'


def _temporary_type(value, drive):
    # Only documented enum values prove a finite expiry. Missing/new values
    # remain unknown and can never authorize another share creation.
    allowed = (2, 3, 4) if drive == 'quark' else (0, -1)
    return ((type(value) is int and value in allowed)
            or (isinstance(value, str) and value in tuple(str(v) for v in allowed)))


def _baidu_ids(row):
    values = row.get('fsIds')
    if (not isinstance(values, list) or not values
            or any(type(value) not in (int, str) or not str(value).isdigit()
                   or int(value) <= 0 for value in values)):
        raise _ShareReadError('share_history_incomplete')
    return [str(value) for value in values]


def _finish_quark(adapter, record, persist):
    sid = record.get('share_id')
    if not sid:
        info = _quark(adapter, 'task', task_id=record['task_id'], retry_index='0')
        data = info.get('data', {})
        if data.get('status') == 3:
            record.update(state='needs_review')
            record.pop('task_id', None)
            if info.get('code') == 41026:
                record['reason_code'] = 'no_shareable_files'
            persist()
            return
        sid = data.get('share_id')
        if not sid:
            return
        record['share_id'] = sid
        persist()
    # This endpoint only reads the existing share link; it does not create one.
    info = _quark(adapter, 'share/password', 'POST', {'share_id': sid})
    data = info.get('data', {})
    record.update(state='created', url=_with_code(_url(data.get('share_url'), 'quark'), data.get('passcode', '')))
    persist()


def _owned_quark(adapter, fid, url):
    pwd_id, passcode, selected, _ = adapter.extract_url(url)
    # The bundled Quark adapter returns integer 0 for a root share URL.
    if str(selected) not in ('', '0', '/'):
        return None
    info = _quark(adapter, 'share/sharepage/token', 'POST', {'pwd_id': pwd_id, 'passcode': passcode},
                  source=True)
    token_data = info.get('data', {})
    stoken = token_data.get('stoken')
    if not stoken:
        raise ValueError('Share verification unavailable')
    info = _quark(adapter, 'share/sharepage/detail', pwd_id=pwd_id, stoken=stoken, pdir_fid='0',
                   _page=1, _size=str(PAGE_SIZE), _fetch_total='1', source=True)
    data, total = info.get('data', {}), info.get('metadata', {}).get('_total')
    rows = data.get('list')
    if (not isinstance(rows, list) or type(total) is not int or total < 0
            or data.get('is_owner') not in (True, False, 0, 1)
            or any(not isinstance(row, dict) or not row.get('fid') for row in rows)):
        raise ValueError('Share verification unavailable')
    if (data.get('is_owner') in (True, 1) and isinstance(rows, list) and len(rows) == 1
            and total == 1 and str(rows[0].get('fid')) == fid
            and rows[0].get('dir', rows[0].get('file_type') == 0) in (True, 1)):
        return {'pwd_id': pwd_id, 'stoken': stoken,
                'permanent': _permanent_type(token_data.get('expired_type')),
                'temporary': _temporary_type(token_data.get('expired_type'), 'quark')}
    return None


class _BaiduLocals(HTMLParser):
    """Read the current inert JSON bootstrap without executing page scripts."""
    def __init__(self):
        super().__init__()
        self.active = False
        self.parts = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        self.active = tag == 'script' and values.get('id') == 'locals-data' and values.get('type') == 'application/json'

    def handle_endtag(self, tag):
        if tag == 'script':
            self.active = False

    def handle_data(self, data):
        if self.active:
            self.parts.append(data)


def _baidu_share_meta(adapter, plain):
    meta = adapter._api_shared_paths(plain)
    if isinstance(meta, dict) and ((meta.get('shareid') and 'file_list' in meta)
            or any(meta.get(key) for key in ('errno', 'error_code', 'code', 'error'))):
        return meta
    # Compatibility for older adapters that returned {} for newer share pages.
    # Current Baidu embeds the same metadata in script#locals-data instead.
    response = adapter._request('GET', plain, params=None)
    html = response.text
    if not isinstance(html, str) or len(html) > 5_000_000:
        raise ValueError('Share verification unavailable')
    parser = _BaiduLocals()
    parser.feed(html)
    data = json.loads(''.join(parser.parts))
    if not isinstance(data, dict):
        raise ValueError('Share verification unavailable')
    return data


def _owned_baidu(adapter, fid, url):
    pwd_id, code, selected, _ = adapter.extract_url(url)
    if selected not in ('', '0', '/'):
        return False
    plain = 'https://pan.baidu.com/s/' + pwd_id
    _check(adapter._api_access_shared(plain, code), 'baidu', source=True)
    meta = _baidu_share_meta(adapter, plain)
    if not isinstance(meta, dict):
        raise ValueError('Share verification unavailable')
    sid = meta.get('shareid')
    roots = meta.get('file_list')
    if isinstance(roots, dict):
        roots = roots.get('list')
    if not sid or not isinstance(roots, list):
        raise ValueError('Share verification unavailable')
    if (not sid or not isinstance(roots, list) or len(roots) != 1
            or not isinstance(roots[0], dict) or str(roots[0].get('fs_id')) != fid
            or roots[0].get('isdir') != 1):
        return False
    # The authenticated user's record endpoint, not the public share uk, is
    # the ownership authority. Both share id and its exact root must agree.
    for page in range(1, MAX_REQUESTS + 1):
        info = _baidu(adapter, 'share/record', page=str(page), desc='1', order='time')
        rows = info.get('list')
        if not isinstance(rows, list) or len(rows) > PAGE_SIZE:
            raise _ShareReadError('share_history_incomplete')
        for row in rows:
            if not isinstance(row, dict):
                raise _ShareReadError('share_history_incomplete')
            if str(row.get('shareId', row.get('shareid', row.get('share_id')))) == str(sid):
                if _baidu_ids(row) != [fid]:
                    return False
                # Exact link and public root were verified above; share ids are
                # scoped by this authenticated account's record list.
                return {'shareid': sid, 'uk': meta.get('share_uk') or meta.get('uk'),
                        'root_path': roots[0].get('path'),
                        'permanent': _permanent_type(row.get('expiredType')),
                        'temporary': _temporary_type(row.get('expiredType'), 'baidu')}
        if not rows:
            return False
    return False


def _existing_permanent(adapter, drive, fid):
    """Find a preexisting exact-folder share without modifying old shares.

    Failure or an incomplete history raises before creation. Every candidate is
    checked using current authenticated ownership and current public root data.
    Return that request's proof with the URL so the caller need not read it twice.
    """
    count = 0
    unresolved = False
    history_total = None
    for page in range(1, MAX_REQUESTS + 1):
        try:
            if drive == 'quark':
                info = _quark(adapter, 'share/mypage/detail', _page=page, _size=PAGE_SIZE,
                              _order_field='created_at', _order_type='desc', _fetch_total='1')
                rows = info.get('data', {}).get('list')
            else:
                info = _baidu(adapter, 'share/record', page=str(page), desc='1', order='time')
                rows = info.get('list')
        except Exception:
            raise _ShareReadError('share_history_unavailable') from None
        if not isinstance(rows, list) or len(rows) > PAGE_SIZE:
            raise _ShareReadError('share_history_incomplete')
        if drive == 'quark':
            metadata = info.get('metadata', {})
            if not isinstance(metadata, dict):
                raise _ShareReadError('share_history_incomplete')
            if '_total' in metadata:
                total = metadata['_total']
                if (type(total) is not int or total < 0
                        or (history_total is not None and total != history_total)):
                    raise _ShareReadError('share_history_incomplete')
                history_total = total
            if history_total is not None and (count + len(rows) > history_total
                                              or (not rows and count != history_total)):
                raise _ShareReadError('share_history_incomplete')
            # Try likely matches first to avoid timing out on unrelated shares.
            # The hint never excludes a candidate or replaces live root verification.
            rows = sorted(rows, key=lambda row: not (isinstance(row, dict) and row.get('first_fid') == fid))
        if not rows:
            if unresolved:
                raise _ShareReadError('share_lookup_unavailable')
            return None
        for row in rows:
            count += 1
            if not isinstance(row, dict) or count > MAX_SHARE_RECORDS:
                raise _ShareReadError('share_history_incomplete')
            if drive == 'quark':
                expiry = row.get('expired_type')
                if _temporary_type(expiry, drive):
                    continue
                # first_file and file_num may describe descendants rather than
                # selected roots. Only the live public root proves an exact
                # single-folder share, including a folder containing many files.
                sid = row.get('share_id')
                if not isinstance(sid, str) or not sid:
                    raise _ShareReadError('share_history_incomplete')
            else:
                if _baidu_ids(row) != [fid]:
                    continue
                if _temporary_type(row.get('expiredType'), drive):
                    continue
                sid = row.get('shareId', row.get('shareid', row.get('share_id')))
                if not sid:
                    raise _ShareReadError('share_history_incomplete')
            try:
                if drive == 'quark':
                    data = _quark(adapter, 'share/password', 'POST', {'share_id': sid},
                                  source=True).get('data', {})
                    url = _with_code(_url(data.get('share_url'), drive), data.get('passcode', ''))
                    owned = _owned_quark(adapter, fid, url)
                else:
                    # Baidu rejects this read with errno=2 without its fixed
                    # per-share signature; it is not an account permission error.
                    sign = hashlib.md5((str(sid) + '_sharesurlinfo!@#').encode()).hexdigest()
                    data = _baidu(adapter, 'share/surlinfoinrecord', shareid=str(sid), sign=sign,
                                  source=True)
                    # The live endpoint commonly returns only a bare short code;
                    # authenticated history already contains the complete link.
                    url = _with_code(_url(row.get('shortlink') or data.get('shorturl'), drive),
                                     data.get('pwd', '') if data.get('pwd') != '0' else '')
                    owned = _owned_baidu(adapter, fid, url)
            except _RemoteError as error:
                # A definitively cancelled/expired candidate cannot be reused.
                # An unreadable candidate must block creation, but need not hide
                # another fully verified share later in this same history.
                unresolved = unresolved or not error.invalid
                continue
            except Exception:
                unresolved = True
                continue
            if owned and owned.get('permanent') is True:
                return url, owned
            if owned and owned.get('temporary') is not True:
                unresolved = True
    raise _ShareReadError('share_history_incomplete')


def _permanent_record(adapter, drive, fid, db, target, *, existing_only=False):
    """Return record, permitted creation and current proof; lookup never creates."""
    stored = db.execute('SELECT payload FROM owned_shares WHERE target=?', (target,)).fetchone()
    record = json.loads(stored[0]) if stored else None
    if record and not record.get('url') and (record.get('task_id') or record.get('share_id')):
        # Resume a known write by reading its task, never by creating it again.
        _finish_quark(adapter, record, lambda: _save(db, target, record))
        if not record.get('url'):
            return record, False, None
    replace = False
    unreadable = False
    if record and record.get('url'):
        try:
            url = _url(record['url'], drive)
            owned = _owned_quark(adapter, fid, url) if drive == 'quark' else _owned_baidu(adapter, fid, url)
            if owned and owned.get('permanent') is True:
                return record, False, owned
            replace = bool(owned) and owned.get('temporary') is True
        except _RemoteError as error:
            replace, unreadable = error.invalid, not error.invalid
        except Exception:
            unreadable = True
    reused = _existing_permanent(adapter, drive, fid)
    if reused:
        url, owned = reused
        record = {'state': 'created', 'url': url}
        _save(db, target, record)
        return record, False, owned
    if record is None:
        if existing_only:
            return {'state': 'not_shared'}, False, None
        record, create = _reserve(db, target)
        return record, create, None
    if replace:
        if existing_only:
            return {'state': 'not_shared'}, False, None
        # Only a verified temporary/invalid old result plus complete history can
        # authorize a replacement. Preserve unknown writes against blind retry.
        record = {'state': 'unknown'}
        _save(db, target, record)
        return record, True, None
    if unreadable:
        raise _ShareReadError('share_verification_unavailable')
    return record, False, None


def share_response(env, payload):
    execution_lock = env.setdefault('_binding_followup_execution_lock', threading.Lock())
    if not execution_lock.acquire(blocking=False):
        return _state('waiting_files')
    try:
        if _busy(env):
            return _state('waiting_files')
        return _share_response(env, payload)
    finally:
        execution_lock.release()


def _share_response(env, payload):
    if not isinstance(payload, dict) or set(payload) - {
            'account_name', 'savepath', 'share_url', 'require_permanent', 'expected_folder_id',
            'existing_only', 'include_files'}:
        return _failure('Invalid owned share request', 400)
    require_permanent = payload.get('require_permanent', False)
    existing_only = payload.get('existing_only', False)
    include_files = payload.get('include_files', False)
    expected_fid = payload.get('expected_folder_id', '')
    if (type(require_permanent) is not bool or type(existing_only) is not bool
            or type(include_files) is not bool or ((existing_only or include_files) and not require_permanent)
            or not isinstance(expected_fid, str)
            or '\x00' in expected_fid or len(expected_fid) > 1000):
        return _failure('Invalid share verification request', 400)
    try:
        path = _path(payload.get('savepath'))
        if path == '/':
            raise ValueError('Refuse root share')
    except (ValueError, TypeError):
        return _failure('Specify an independent destination folder', 400)
    account = payload.get('account_name')
    adapter, drive, error = _account(env, account)
    if error:
        return error
    provided = payload.get('share_url', '')
    if not isinstance(provided, str):
        return _failure('Invalid share URL', 400)
    lock = env.setdefault('_binding_owned_share_lock', threading.RLock())
    with lock:
        stage = 'folder_lookup_unavailable'
        try:
            identity = hashlib.sha256(str(getattr(adapter, 'cookie', '')).encode()).hexdigest()
            fid = _folder(adapter, drive, path)
            # The directory bridge uses full paths as Baidu browse identifiers;
            # share APIs use numeric fs_id. Quark uses the same fid for both.
            catalog_fid = path if drive == 'baidu' and expected_fid.startswith('/') else fid
            if expected_fid and expected_fid != catalog_fid:
                return _state('needs_review')
            owned = None
            url = _url(provided, drive) if provided else ''
            if not url:
                # Cookie refresh must not create a fresh public link. Reuse is
                # still authorized by current account ownership on every read.
                target = json.dumps([account, drive, path, fid], separators=(',', ':'))
                with closing(_journal(env)) as db:
                    if require_permanent:
                        stage = 'share_verification_unavailable'
                        options = {'existing_only': True} if existing_only else {}
                        record, create, owned = _permanent_record(adapter, drive, fid, db, target, **options)
                    else:
                        record, create = _reserve(db, target)
                    persist = lambda: _save(db, target, record)
                    if create:
                        if existing_only:
                            return _state('needs_review')
                        stage = 'share_creation_unknown'
                        _create(adapter, drive, fid, path, record, persist)
                    stage = 'share_verification_unavailable'
                    if (record.get('task_id') or record.get('share_id')) and not record.get('url'):
                        _finish_quark(adapter, record, persist)
                    if not record.get('url'):
                        if existing_only and record.get('state') == 'not_shared':
                            return _state('not_shared', reason_code='no_existing_permanent_share')
                        reason = {'reason_code': 'no_shareable_files'} if record.get('reason_code') == 'no_shareable_files' else {}
                        return _state(record.get('state', 'unknown'), **reason)
                    url = _url(record['url'], drive)
            stage = 'share_verification_unavailable'
            # A permanent record/history candidate may already have a current
            # exact-root proof from this request. Never persist or reuse that
            # proof across requests; new/provided shares still need a live read.
            if owned is None:
                owned = _owned_quark(adapter, fid, url) if drive == 'quark' else _owned_baidu(adapter, fid, url)
            if not owned:
                return _state('needs_review')
            if require_permanent and owned.get('permanent') is not True:
                return _state('needs_review')
            if require_permanent and not include_files:
                # Catalog copying only needs the exact root and expiry proof.
                data = {'files': []}
            elif drive == 'quark' or include_files:
                # Walk from the exact public root just verified. Source-share
                # unwrapping would lose meaningful season/subfolder names.
                root = fid
                if drive == 'baidu':
                    root = _path(owned['root_path'])
                    if root == '/' or not owned['uk']:
                        return _state('unavailable')
                listing = _Listing(adapter, drive, owned)
                files = listing.walk(root, '')
                data = {'files': files, 'complete': listing.complete}
                if not listing.complete:
                    return _state('unavailable')
            else:
                source, status = source_response(env, account, url)
                data = source.get('data', {})
                if status != 200 or data.get('state') != 'available' or data.get('complete') is not True:
                    return _state('unavailable')
            current, current_drive, current_error = _account(env, account)
            if (current_error or current_drive != drive
                    or hashlib.sha256(str(getattr(current, 'cookie', '')).encode()).hexdigest() != identity
                    or _folder(current, drive, path) != fid):
                return _state('needs_review')
            return _state('available', owned=True, account_name=account, drive_type=drive, savepath=path,
                          folder_id=catalog_fid, permanent=owned.get('permanent') is True,
                          url=url, complete=True, files=data['files'])
        except _ShareReadError as error:
            return _state('unavailable', reason_code=error.reason_code)
        except Exception:
            # Mutations are journaled before execution; a later call only reads
            # the stored task/result. Never leak upstream bodies or credentials.
            return _state('unknown' if stage == 'share_creation_unknown' else 'unavailable',
                          reason_code=stage)


def register_routes(app, env):
    from flask import jsonify, request

    def share():
        try:
            authenticated = bool(env['is_login']())
        except Exception:
            authenticated = False
        payload, status = (share_response(env, request.get_json(silent=True)) if authenticated
                           else _failure('Authentication required', 401))
        return jsonify(payload), status

    app.add_url_rule('/api/binding/owned-share', 'binding_owned_share', share, methods=['POST'])
