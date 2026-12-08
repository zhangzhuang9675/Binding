"""Display and explicitly recheck the exact share used by a registration or task."""
import hashlib
import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone

from .cas_client import CasClient, CasError
from .followup import task_key
from .remote_library import account_summary, service_identity
from .share_identity import share_identity


PROBE_STATES = {'available', 'empty', 'invalid', 'auth_required', 'access_denied', 'unavailable'}
DRIVES = {'pan.baidu.com': 'baidu', 'pan.quark.cn': 'quark'}


def _result(status, checked_at=None):
    return {'status': status, 'checked_at': checked_at}


def _valid_target(target):
    if not isinstance(target, dict):
        return False
    if set(target) == {'task_key'}:
        return isinstance(target['task_key'], str) and re.fullmatch('[a-f0-9]{64}', target['task_key'])
    return (set(target) == {'resource_id', 'url'} and type(target['resource_id']) is int
            and 0 < target['resource_id'] <= 2**63 - 1 and isinstance(target['url'], str)
            and 0 < len(target['url']) <= 4000)


def _account(accounts, drive, name):
    choices = [item for item in accounts if item['drive'] == drive and item['enabled']]
    if name and name != 'auto':
        return next((item for item in choices if item['account'] == name), None)
    # Auto-selected tasks use the first live adapter at execution time.
    # Configuration alone cannot identify it if several accounts qualify.
    return choices[0] if len(choices) == 1 else None


def _resolve(app, targets, data, db, *, prefer_linked=False):
    accounts = account_summary(data)
    tasks = {}
    if any('task_key' in target for target in targets):
        for item in data['tasklist']:
            key = task_key(item)
            tasks[key] = item if key not in tasks else None
    settings = {k: json.loads(v) for k, v in db.execute(
        "SELECT key,value FROM settings WHERE key IN ('baidu_account','quark_account')")}
    sources = {}
    service = service_identity(*app.credentials()) if prefer_linked else None
    for target in targets:
        linked_identity = None
        if 'resource_id' in target:
            rid, url = target['resource_id'], target['url']
            if rid not in sources:
                try:
                    row = app.resources.get(rid)
                except ValueError:
                    row = {}
                sources[rid] = {row.get(d + '_url'): d for d in DRIVES.values()}
                sources[rid].update({s['url']: s['drive'] for s in row.get('source_links') or []})
            drive = sources[rid].get(url)
            if not drive:
                yield 'changed'
                continue
            name = settings.get(drive + '_account')
            if prefer_linked:
                confirmed = db.execute('''SELECT DISTINCT l.account,l.account_fingerprint FROM transfer_task_links l
                    JOIN discovered_resources r ON r.id=l.resource_id AND l.work_key=json_extract(r.payload,'$.work_key')
                    WHERE r.deleted_at IS NULL AND l.resource_id=? AND l.share_url=? AND l.service=? AND l.drive=?''',
                    (rid, url, service, drive)).fetchall()
                if len(confirmed) > 1:
                    yield 'changed'
                    continue
                if confirmed:
                    name, linked_identity = confirmed[0]
        else:
            task = tasks.get(target['task_key'])
            if not task:
                yield 'changed'
                continue
            url, name = task.get('shareurl'), task.get('account_name')
            drive = None
        identity = share_identity(url, include_fragment=True)
        provider = DRIVES.get(identity[0]) if identity else None
        if not provider or (drive and drive != provider):
            yield 'unsupported'
            continue
        account = _account(accounts, provider, name)
        if not account:
            yield 'auth_required'
            continue
        if linked_identity is not None and account['fingerprint'] != linked_identity:
            yield 'changed'
            continue
        yield (provider, account['account'], account['fingerprint'], url)


def _cache_key(service, source):
    return hashlib.sha256(json.dumps(['directory-content-v2', service, *source], ensure_ascii=False).encode()).hexdigest()


def _cached(db, service, source):
    drive, account, fingerprint, url = source
    # Follow-up availability alone can describe an empty directory. Their
    # negative evidence is also limited to exact, plain sources.
    # Legacy follow-ups can discard folder fragments and nonstandard password
    # parameters. Only a plain root share can reuse their access evidence.
    legacy_exact = bool(re.fullmatch(r'https://[^/]+/s/\w+/?(?:\?pwd=[A-Za-z0-9]+)?', url, re.ASCII))
    row = db.execute("""
        SELECT status, checked_at FROM (
            SELECT status, checked_at FROM source_link_checks WHERE cache_key=?
            UNION ALL
            SELECT status, last_checked_at FROM source_link_health
            WHERE ? AND service=? AND drive=? AND account=? AND account_fingerprint=? AND source_url=?
              AND (status IN ('unavailable','auth_required') OR (drive='quark' AND status='invalid'))
        ) WHERE checked_at IS NOT NULL ORDER BY checked_at DESC LIMIT 1
    """, (_cache_key(service, source), legacy_exact, service, drive, account, fingerprint, url)).fetchone()
    return _result(*row) if row else _result('unchecked')


def source_link_status(app, payload, *, check=False):
    targets = [payload] if check else None
    if not check and isinstance(payload, dict) and set(payload) == {'targets'}:
        targets = payload['targets']
    if (not isinstance(targets, list) or len(targets) > 100
            or any(not _valid_target(target) for target in targets)):
        raise ValueError('请指定当前登记或任务的来源链接')
    if not targets:
        return {'items': []}
    credentials = app.credentials()
    service = service_identity(*credentials)
    results = [_result('unavailable') for _ in targets]
    if not service:
        return results[0] if check else {'items': results}
    client = CasClient(*credentials)
    try:
        data = client.read_data()
        with closing(sqlite3.connect(app.web_path, timeout=10)) as db:
            sources = list(_resolve(app, targets, data, db))
            if check and not isinstance(sources[0], str):
                source = sources[0]
                _, name, _, url = source
                stamp = datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')
                try:
                    state = client.source_link_status(name, url).get('state')
                except (CasError, OSError):
                    state = 'unavailable'
                # Edits, relogins and service changes during a provider request
                # must not attach its result to the replacement source.
                if app.credentials() != credentials or next(_resolve(app, targets, client.read_data(), db)) != source:
                    return _result('changed')
                with db:
                    db.execute("""INSERT INTO source_link_checks(cache_key,status,checked_at) VALUES(?,?,?)
                        ON CONFLICT(cache_key) DO UPDATE SET status=excluded.status,checked_at=excluded.checked_at
                        WHERE excluded.checked_at >= source_link_checks.checked_at""",
                        (_cache_key(service, source), state if state in PROBE_STATES else 'unavailable', stamp))
            results = [_result(s) if isinstance(s, str) else _cached(db, service, s) for s in sources]
    except (CasError, OSError):
        pass
    return results[0] if check else {'items': results}


def validate_manual_retry(app, payload):
    """Recheck the web-side evidence for paused tasks before forwarding a run."""
    if not isinstance(payload, dict) or payload.get('retry_paused') is not True:
        return
    rows = payload.get('tasklist')
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError('请选择当前已保存的转存任务')
    targets = [{'task_key': row.get('_binding_task_key')} for row in rows if row.get('shareurl_ban')]
    if not targets:
        raise ValueError('请重新核验需要重试的任务')
    for offset in range(0, len(targets), 100):
        items = source_link_status(app, {'targets': targets[offset:offset + 100]})['items']
        if any(item['status'] != 'available' for item in items):
            raise ValueError('来源状态已变化，请重新核验后运行')
