"""Read native share counters without opening public shares or changing files.

Baidu counters come from the authenticated share/record response. Current path
identity is resolved in batches through api/filemetas, never historical names.
Quark's authenticated history exposes counters but no verified exact root set;
first_file may be a descendant, so it cannot safely attribute folder counters.
"""
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import threading
import time

from .cas_followup_bridge import _account, _check, _failure, _ok, _path

MAX_FOLDERS = 1000
MAX_RECORDS = 300
MAX_PAGES = 30
METADATA_BATCH = 20
READ_BUDGET = 25
MAX_COUNTER = 2**53 - 1
COUNTERS = {'views': 'vCnt', 'downloads': 'dCnt', 'saves': 'tCnt'}


class _ReadFailure(Exception):
    def __init__(self, reason_code):
        self.reason_code = reason_code


def _unknown():
    return {'views': None, 'downloads': None, 'saves': None, 'share_count': 0, 'state': 'unavailable'}


def _counter(value):
    if isinstance(value, str) and value.isascii() and value.isdigit():
        value = int(value) if len(value) <= 16 else None
    return value if type(value) is int and 0 <= value <= MAX_COUNTER else None


def _fid(value):
    return ((type(value) is int and value > 0)
            or (isinstance(value, str) and value.isascii() and value.isdigit() and int(value) > 0))


def _read(adapter, endpoint, deadline, **params):
    remaining = deadline - time.monotonic()
    if remaining <= .05:
        raise _ReadFailure('statistics_timeout')
    if endpoint not in ('api/filemetas', 'share/record'):
        raise _ReadFailure('statistics_unavailable')
    url = 'https://pan.baidu.com/' + endpoint
    params = {**params, 'app_id': '250528'}
    try:
        # The v0.8.18 _request helper fixes timeout=30 internally, which cannot
        # bound an account-wide batch. Reuse its authenticated session/headers
        # with a shorter timeout; no credential leaves this request boundary.
        session = getattr(adapter, '_session', None)
        if session is not None:
            response = session.request('GET', url, params=params,
                                       headers=adapter._get_headers(url),
                                       timeout=min(5, remaining / 2))
        else:
            # Small protocol fixtures have no requests.Session.
            response = adapter._request('GET', url, params=params)
        return _check(response.json(), 'baidu')
    except _ReadFailure:
        raise
    except Exception:
        raise _ReadFailure('statistics_unavailable') from None


def _folders(payload):
    if (not isinstance(payload, dict) or set(payload) != {'account_name', 'folders'}
            or not isinstance(payload['folders'], list) or len(payload['folders']) > MAX_FOLDERS):
        raise ValueError
    result = {}
    paths = set()
    for item in payload['folders']:
        if not isinstance(item, dict) or set(item) != {'folder_id', 'path'}:
            raise ValueError
        fid, path = item['folder_id'], item['path']
        if (not isinstance(fid, str) or not fid or len(fid) > 2000 or '\x00' in fid
                or not isinstance(path, str) or len(path) > 2000 or path != _path(path)
                or path == '/' or fid in result or path in paths):
            raise ValueError
        result[fid] = path
        paths.add(path)
    return result


def _folder_ids(adapter, folders, deadline):
    by_path = {path: fid for fid, path in folders.items()}
    mapped, missing = {}, set(folders)
    paths = list(by_path)
    for start in range(0, len(paths), METADATA_BATCH):
        batch = paths[start:start + METADATA_BATCH]
        info = _read(adapter, 'api/filemetas', deadline,
                     target=json.dumps(batch, ensure_ascii=False), dlink='0', thumb='0', extra='0',
                     clienttype='0', web='1')
        rows = info.get('info')
        if not isinstance(rows, list) or len(rows) > len(batch):
            raise _ReadFailure('statistics_folder_unavailable')
        seen = set()
        for row in rows:
            if (not isinstance(row, dict) or row.get('path') not in batch
                    or row['path'] in seen):
                raise _ReadFailure('statistics_folder_unavailable')
            seen.add(row['path'])
            indexed_id = by_path[row['path']]
            if row.get('isdir') != 1 or not _fid(row.get('fs_id')):
                continue
            remote_id = str(row['fs_id'])
            if indexed_id not in (row['path'], remote_id):
                continue
            if remote_id in mapped:
                raise _ReadFailure('statistics_folder_unavailable')
            mapped[remote_id] = indexed_id
            missing.discard(indexed_id)
    return mapped, missing


def _history(adapter, deadline):
    records, seen = [], set()
    for page in range(1, MAX_PAGES + 1):
        try:
            info = _read(adapter, 'share/record', deadline, page=str(page), desc='1', order='time')
        except _ReadFailure as error:
            return records, False, error.reason_code
        rows = info.get('list')
        # Baidu's count is the current page's count, not the account total.
        if (not isinstance(rows, list) or len(rows) > 200
                or ('count' in info and (type(info['count']) is not int or info['count'] != len(rows)))):
            return records, False, 'statistics_history_incomplete'
        if not rows:
            return records, True, ''
        for row in rows:
            if not isinstance(row, dict) or not _fid(row.get('shareId')):
                return records, False, 'statistics_history_incomplete'
            sid = str(row['shareId'])
            if sid in seen or len(records) >= MAX_RECORDS:
                return records, False, 'statistics_history_incomplete'
            seen.add(sid)
            records.append(row)
    return records, False, 'statistics_history_incomplete'


def _collect(adapter, folders, deadline):
    result = {fid: _unknown() for fid in folders}
    try:
        mapping, missing = _folder_ids(adapter, folders, deadline)
    except _ReadFailure as error:
        return result, 'unavailable', False, 0, error.reason_code
    records, complete, reason = _history(adapter, deadline)
    matches = defaultdict(list)
    excluded = False
    uncertain = set()
    for record in records:
        ids = record.get('fsIds')
        if not isinstance(ids, list) or not ids or any(not _fid(fid) for fid in ids):
            excluded = True
            uncertain.update(mapping.values())
            continue
        if len(ids) != 1:
            excluded = True
            uncertain.update(mapping[str(fid)] for fid in ids if str(fid) in mapping)
            continue
        indexed_id = mapping.get(str(ids[0]))
        if indexed_id is not None:
            matches[indexed_id].append(record)
    missing_counters = False
    for indexed_id in mapping.values():
        rows = matches[indexed_id]
        entry = result[indexed_id]
        if not rows:
            if complete and indexed_id not in uncertain:
                entry['state'] = 'no_shares'
            continue
        entry.update(state='available', share_count=len(rows))
        for label, key in COUNTERS.items():
            values = [_counter(row.get(key)) for row in rows]
            if all(v is not None for v in values) and sum(values) <= MAX_COUNTER:
                entry[label] = sum(values)
            else:
                missing_counters = True
    if complete and not missing and not excluded and not missing_counters:
        return result, 'available', True, len(records), ''
    state = 'partial' if any(v['state'] in ('available', 'no_shares') for v in result.values()) else 'unavailable'
    return result, state, False, len(records), (reason or 'statistics_scope_partial')


def statistics_response(env, payload):
    try:
        folders = _folders(payload)
    except (ValueError, TypeError, KeyError):
        return _failure('Invalid share statistics request', 400)
    account = payload['account_name']
    adapter, drive, error = _account(env, account)
    if error:
        return error
    empty = {fid: _unknown() for fid in folders}
    def response(values, state, complete, count=0, reason=''):
        return _ok({'account_name': account, 'drive_type': drive, 'state': state, 'complete': complete,
                    'folder_stats': values, 'record_count': count,
                    'updated_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
                    'reason_code': reason})
    if drive == 'quark':
        return response(empty, 'unsupported', False, reason='statistics_root_unavailable')
    if not folders:
        return response({}, 'available', True)
    locks = env.setdefault('_binding_share_statistics_locks', {})
    lock = locks.setdefault((drive, account), threading.Lock())
    if not lock.acquire(blocking=False):
        return response(empty, 'unavailable', False, reason='statistics_busy')
    try:
        identity = hashlib.sha256(str(getattr(adapter, 'cookie', '')).encode()).hexdigest()
        values, state, complete, count, reason = _collect(adapter, folders, time.monotonic() + READ_BUDGET)
        current, current_drive, current_error = _account(env, account)
        if (current_error or current_drive != drive
                or hashlib.sha256(str(getattr(current, 'cookie', '')).encode()).hexdigest() != identity):
            return response(empty, 'unavailable', False, reason='statistics_account_changed')
        return response(values, state, complete, count, reason)
    except Exception:
        return response(empty, 'unavailable', False, reason='statistics_unavailable')
    finally:
        lock.release()


def register_routes(app, env):
    from flask import jsonify, request

    def statistics():
        try:
            authenticated = bool(env['is_login']())
        except Exception:
            authenticated = False
        payload, status = (statistics_response(env, request.get_json(silent=True)) if authenticated
                           else _failure('Authentication required', 401))
        return jsonify(payload), status

    app.add_url_rule('/api/binding/share-statistics', 'binding_share_statistics', statistics, methods=['POST'])
