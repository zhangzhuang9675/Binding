"""Private follow-up boundary for the bundled engine; never performs transfers.

Only allowlisted file metadata leaves this module. Upstream adapter convenience
methods have unbounded loops (and Baidu's token helper conflates network errors
with expiration), so listing uses their individual page request primitives.
"""
import copy
import json
import math
import re
import threading
from contextlib import nullcontext
from functools import wraps
from urllib.parse import urlsplit


MAX_ITEMS = 10000
MAX_REQUESTS = 300
MAX_DEPTH = 32
PAGE_SIZE = 200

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
            invalid = isinstance(message, str) and any(text in message for text in (
                '分享已取消', '分享已失效', '分享已过期', '分享链接已失效',
                '分享链接已过期', '分享不存在', '分享已被取消', '分享文件已被删除'))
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
    def __init__(self, adapter, drive, share=None):
        self.adapter, self.drive, self.share = adapter, drive, share
        self.requests = 0
        self.entries = 0
        self.complete = True
        self.seen = set()

    def directory(self, fid):
        entries, seen, names, count = [], set(), set(), 0
        for page in range(1, MAX_REQUESTS + 1):
            if self.requests >= MAX_REQUESTS or self.entries >= MAX_ITEMS:
                self.complete = False
                break
            self.requests += 1
            if self.drive == 'quark':
                params = {'pr': 'ucpro', 'fr': 'pc', 'pdir_fid': fid, '_page': page,
                          '_size': str(PAGE_SIZE), '_fetch_total': '1',
                          '_sort': 'file_type:asc,updated_at:desc'}
                endpoint = 'file/sort'
                if self.share:
                    params.update(pwd_id=self.share['pwd_id'], stoken=self.share['stoken'],
                                  _fetch_share=1, fetch_share_full_path=0)
                    endpoint = 'share/sharepage/detail'
                info = self.adapter._send_request(
                    'GET', self.adapter.BASE_URL + '/1/clouddrive/' + endpoint,
                    params=params, timeout=20).json()
            elif self.share:
                info = self.adapter._api_list_shared_paths(
                    fid, self.share['uk'], self.share['shareid'], page=page, size=PAGE_SIZE)
            else:
                info = self.adapter._request('POST', 'https://pan.baidu.com/api/list', params={
                    'clienttype': '0', 'web': '1', 'channel': 'chunlei', 'order': 'name',
                    'desc': '0', 'num': str(PAGE_SIZE), 'page': str(page), 'dir': fid}).json()
            info = _check(info, self.drive, bool(self.share))
            rows = info.get('list') if self.drive == 'baidu' else info.get('data', {}).get('list')
            if not isinstance(rows, list) or len(rows) > PAGE_SIZE:
                raise _RemoteError()
            for raw in rows:
                if self.entries >= MAX_ITEMS:
                    self.complete = False
                    return entries
                entry, folder = _entry(raw, self.drive == 'baidu')
                if self.drive == 'baidu' and entry['fid'] != fid.rstrip('/') + '/' + entry['name']:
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
            if total == count or (total is None and len(rows) < PAGE_SIZE):
                return entries
            if not rows:
                self.complete = False
                return entries
        self.complete = False
        return entries

    def walk(self, fid, path, depth=0, initial=None):
        files = []
        if depth > MAX_DEPTH or str(fid) in self.seen:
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


def snapshot_response(env, account_name, savepath):
    try:
        path = _path(savepath)
    except ValueError:
        return _failure('Invalid destination path', 400)
    adapter, drive, error = _account(env, account_name)
    if error:
        return error
    try:
        if drive == 'baidu':
            fid = path
        elif path == '/':
            fid = '0'
        else:
            resolved = adapter.get_fids([path])
            if not isinstance(resolved, list) or len(resolved) != 1 or not resolved[0].get('fid'):
                return _failure('Destination unavailable', 502)
            fid = str(resolved[0]['fid'])
        listing = _Listing(adapter, drive)
        files = listing.walk(fid, path)
        return _ok({'complete': listing.complete, 'files': files,
                    'account_name': account_name, 'drive_type': drive})
    except Exception:
        return _failure('Destination unavailable', 502)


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
        @wraps(original)
        def scheduled(*args, **kwargs):
            with execution_lock:
                return original(*args, **kwargs)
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
    if not isinstance(payload, dict) or not isinstance(payload.get('expected'), dict) or not payload['expected']:
        return _failure('Expected complete task is required', 400)
    action, expected = payload.get('action'), payload['expected']
    if action not in ('remove', 'replace'):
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
            if len(matches) != 1:
                return _failure('Task changed or is ambiguous', 409)
            updated = copy.deepcopy(current)
            index = matches[0]
            if action == 'remove':
                updated['tasklist'].pop(index)
            else:
                updated['tasklist'][index].update(replacement)
                updated['tasklist'][index].pop('shareurl_ban', None)
            if env['_save_config_to_db'](updated) is not True:
                return _failure('Task persistence failed; reconcile before retry', 502)
            env['config_data'] = updated
        return _ok({'action': action})
    except Exception:
        return _failure('Task mutation unavailable; reconcile before retry', 502)
    finally:
        execution_lock.release()


def register_routes(app, env):
    from flask import jsonify, request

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
                                                  request.args.get('savepath', '')))

    def source():
        def read():
            payload = request.get_json(silent=True)
            if not isinstance(payload, dict):
                return _failure('Invalid source request', 400)
            return source_response(env, payload.get('account_name'), payload.get('shareurl'))
        return dispatch(read)

    def task():
        return dispatch(lambda: task_response(env, request.get_json(silent=True)))

    app.add_url_rule('/api/binding/followup/snapshot', 'binding_followup_snapshot', snapshot, methods=['GET'])
    app.add_url_rule('/api/binding/followup/source', 'binding_followup_source', source, methods=['POST'])
    app.add_url_rule('/api/binding/followup/task', 'binding_followup_task', task, methods=['POST'])
