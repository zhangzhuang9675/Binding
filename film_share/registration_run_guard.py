"""Resolve a bundled engine task to its confirmed registration before writing."""
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from .cas_client import CasClient, CasError
from .engine_proxy import EngineConnection
from .episodes import MAX_EPISODES, missing_pattern
from .followup import association_versions, schedule_identity, task_key
from .registration_destinations import confirmed_destinations, _overlap
from .registration_folder_audit import _candidates, generated_default
from .registration_sync import _scope as source_progress_scope
from .remote_library import service_identity
from .resources import Resources, _episode_filter, _episode_pattern, _target_path, ordered_drive_sources
from .transfer_links import TransferLinks
from .web_store import WEB_SCHEMA_COMPONENT


class RegistrationRunUnverified(ValueError):
    """A formerly registered or ambiguous task must stop before submitting files."""


def _uid(service, work, drive, version, url, path):
    return str(uuid5(NAMESPACE_URL, '\0'.join((service, work, drive, version, url, path))))


def _retired_uid_key(uid):
    # A tagged identity is distinct from a task-version hash in the retirement table.
    return 'uid:' + uid


def _manual_version(task):
    # The manual retry route removes only the source pause and an empty week.
    return {k: v for k, v in task.items() if k != 'shareurl_ban' and not (k == 'runweek' and v == [])}


def _filters(resource, drive, source):
    claims = {(tuple(_episode_filter(item.get('episodes', ''))), item.get('start_episode'))
              for item in resource.get('source_links', []) if item.get('drive') == drive and item.get('url') == source}
    if not claims and source == resource.get(drive + '_url'):
        claims.add((tuple(_episode_filter(resource.get(drive + '_episodes', ''))), None))
    if len(claims) != 1:
        raise RegistrationRunUnverified('登记来源的集数筛选有冲突')
    episodes, start = claims.pop()
    if start is not None and (episodes or type(start) is not int or not 1 <= start <= MAX_EPISODES):
        raise RegistrationRunUnverified('登记来源的起始集数不明确')
    return episodes or None, start


def _managed_filter(db, service, row, resource, current, episodes, start):
    pattern = current.get('pattern', '')
    if episodes and pattern == _episode_pattern(episodes, resource.get('season')):
        return True
    if start and pattern == missing_pattern((), resource.get('season') or 1, start):
        return True
    # A registration without a season generated a season-one filter. Once the
    # season is confirmed, only accept that exact default on our original task.
    # The incremental selector still enforces the confirmed season and start.
    if (start and (resource.get('season') or 1) > 1
            and current.get('update_subdir') == '(?!)' and not current.get('update_subdir_resave_mode')
            and not current.get('replace') and not current.get('startfid')
            and current.get('task_uid') == _uid(service, row['work_key'], row['drive'],
                                                row['account_fingerprint'], row['share_url'], row['save_path'])
            and pattern == missing_pattern((), 1, start)):
        return True
    follow = db.execute('''SELECT payload FROM followups WHERE service=? AND work_key=?
        AND account=? AND account_fingerprint=? AND path=?''',
        (service, row['work_key'], row['account'], row['account_fingerprint'], row['save_path'])).fetchone()
    if follow:
        evidence = json.loads(follow[0])
        return (evidence.get('managed_pattern') is True and not evidence.get('pending')
                and isinstance(evidence.get('task'), dict) and schedule_identity(evidence['task']) == schedule_identity(current))
    return False


def _live_config(path, service):
    engine = EngineConnection(path.parent / 'engine' / 'credentials.json')
    if service_identity(engine.base, engine.token) != service:
        raise RegistrationRunUnverified('引擎服务身份已变化')
    return CasClient(engine.base, engine.token).read_data()


def _registered_total(db, service, resource):
    total = (resource.get('analysis') or {}).get('total_episodes')
    record = db.execute('SELECT progress FROM registration_source_sync WHERE service=? AND resource_id=? AND scope=?',
                        (service, resource['id'], source_progress_scope(resource))).fetchone()
    if record:
        progress = json.loads(record['progress'])
        observed = progress.get('total')
        if (isinstance(observed, list) and len(observed) == 2 and observed[1] in ('集', '期')
                and (not resource.get('season') or progress.get('season') in (None, resource['season']))):
            total = observed[0]
    return total if type(total) is int and 1 <= total <= MAX_EPISODES else None


def _source_task_order(resource, row, links, live):
    urls = list(dict.fromkeys(s['url'] for s in ordered_drive_sources(resource, row['drive'])))
    siblings = [r for r in links if r['resource_id'] == resource['id'] and r['work_key'] == row['work_key']
                and r['drive'] == row['drive'] and r['account'] == row['account']
                and r['account_fingerprint'] == row['account_fingerprint'] and r['save_path'] == row['save_path']]
    group = {resource['id']: {'tasks': [], 'stale_count': 0}}
    TransferLinks.project_confirmed_links(siblings, group, live)
    confirmed = {item['task_key'] for item in group[resource['id']]['tasks']}
    by_url = {}
    for task in live['tasklist']:
        key = task_key(task)
        if key in confirmed and task.get('shareurl') in urls:
            if task['shareurl'] in by_url:
                raise RegistrationRunUnverified('同一登记来源关联了多个任务')
            by_url[task['shareurl']] = key
    return tuple(by_url[url] for url in urls if url in by_url)


def registration_run_scope(task, config, *, db_path=None, service=None, read_live=None):
    """None denotes an independent task. An unresolved registration always raises.

    Both the checked-out task and its adapter account must match the current
    engine. No cookie, task configuration or share URL is persisted by this lookup.
    """
    db_path = db_path or os.environ.get('BINDING_REGISTRATION_DB')
    service = service or os.environ.get('BINDING_REGISTRATION_SERVICE')
    if not (db_path or service or os.environ.get('BINDING_FOLLOWUP_BRIDGE') == '1'):
        return None
    if not db_path or not service:
        raise RegistrationRunUnverified('未配置作品登记核对')
    try:
        path = Path(db_path).resolve()
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=5)) as db:
            db.row_factory = sqlite3.Row
            return _resolve(db, task, config, service, read_live or (lambda: _live_config(path, service)))
    except RegistrationRunUnverified:
        raise
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError, CasError):
        raise RegistrationRunUnverified('无法核对作品登记或引擎配置') from None


def _resolve(db, task, config, service, read_live):
    source = task.get('shareurl', '')
    try:
        folder = _target_path(task.get('savepath', ''))
    except ValueError:
        folder = ''
    account = task.get('account_name', '')
    uid = task.get('task_uid')
    # A generated task can still be recognized after its source or target was
    # edited, and while its engine save is committed but not yet linked.
    links = db.execute('SELECT * FROM transfer_task_links WHERE service=?', (service,)).fetchall()
    # A scheduled engine can load new code before the web service upgrades its database.
    schema = db.execute('SELECT COALESCE(MAX(version),0) FROM schema_migrations WHERE component=?',
                        (WEB_SCHEMA_COMPONENT,)).fetchone()[0]
    near = [r for r in links if r['share_url'] == source or (folder and r['account'] == account and _overlap(r['save_path'], folder))
            or (uid and uid == _uid(service, r['work_key'], r['drive'], r['account_fingerprint'],
                                    r['share_url'], r['save_path']))]
    drive = TransferLinks._infer_drive(source)
    def check_retired():
        if schema < 21:
            return
        retired_uid = _retired_uid_key(uid) if isinstance(uid, str) and uid else None
        version = TransferLinks._account_fingerprint(config, drive, account)
        retired = db.execute('''SELECT work_key,task_key FROM retired_registration_sources
            WHERE service=? AND ((drive=? AND share_url=?) OR task_key=?)''', (service, drive, source, retired_uid))
        versions = set(association_versions(task))
        if any(old_key == retired_uid or old_key in versions
               or (uid and version and uid == _uid(service, work, drive, version, source, folder))
               for work, old_key in retired):
            raise RegistrationRunUnverified('登记已移除此来源，已停止转存')
    if not near:
        check_retired()
        if drive:
            if uid and account and folder:
                version = TransferLinks._account_fingerprint(config, drive, account)
                deleted = db.execute("""SELECT DISTINCT json_extract(payload,'$.work_key')
                    FROM discovered_resources WHERE deleted_at IS NOT NULL AND
                    (json_extract(payload,?)=? OR EXISTS (SELECT 1 FROM json_each(discovered_resources.payload,'$.source_links')
                    WHERE json_extract(value,'$.drive')=? AND json_extract(value,'$.url')=?))""",
                    ('$.' + drive + '_url', source, drive, source))
                if version and any(key and uid == _uid(service, key, drive, version, source, folder) for (key,) in deleted):
                    raise RegistrationRunUnverified('作品登记已删除，已停止转存')
            work = db.execute("""SELECT 1 FROM discovered_resources
                WHERE deleted_at IS NULL AND (json_extract(payload,?)=? OR EXISTS (
                SELECT 1 FROM json_each(discovered_resources.payload,'$.source_links')
                WHERE json_extract(value,'$.drive')=? AND json_extract(value,'$.url')=?)) LIMIT 1""",
                ('$.' + drive + '_url', source, drive, source)).fetchone()
            if work:
                raise RegistrationRunUnverified('登记任务正在等待确认')
        return None

    live = read_live()
    db.execute('BEGIN')
    # Allow registration/engine writes during the HTTP read. All local
    # evidence used for submission must then belong to one coherent snapshot.
    latest_links = db.execute('SELECT * FROM transfer_task_links WHERE service=?', (service,)).fetchall()
    if links != latest_links:
        raise RegistrationRunUnverified('核对期间任务关联已变化')
    tasks = live['tasklist']
    versions = {key for t in tasks for key in association_versions(t)}
    matches = [t for t in tasks if t == task or _manual_version(t) == task]
    valid = []
    if len(matches) == 1:
        current = matches[0]
        keys = set(association_versions(current))
        valid = [r for r in near if r['task_key'] in keys and r['share_url'] == source
                 and r['account'] == account and r['save_path'] == folder]
    if not valid:
        check_retired()
        # An independent copy of a source in another folder is not the same
        # task if the original confirmation is still present in this engine.
        if len(matches) == 1 and all(r['share_url'] == source
               and (r['save_path'] != folder or r['account'] != account) and r['task_key'] in versions
               for r in near) and all(not uid or uid != t.get('task_uid') for t in tasks
                                     if any(r['task_key'] in association_versions(t) for r in near)):
            return None
        raise RegistrationRunUnverified('登记任务的来源、账号、版本或目标目录已变化')
    registered = [(row, db.execute('SELECT * FROM discovered_resources WHERE id=?', (row['resource_id'],)).fetchone())
                  for row in valid]
    if any(not raw for _, raw in registered):
        raise RegistrationRunUnverified('无法核对任务原登记')
    if len({row['work_key'] for row, _ in registered}) != 1:
        raise RegistrationRunUnverified('同一转存任务关联了多个作品')
    active = [(row, raw) for row, raw in registered if not raw['deleted_at']]
    if not active:
        raise RegistrationRunUnverified('作品登记已删除，已停止转存')
    scopes = []
    for row, raw in active:
        resource = Resources._row(raw)
        drive = row['drive']
        if resource.get('work_key') != row['work_key'] or not account or account == 'auto':
            raise RegistrationRunUnverified('作品或账号关联已变化')
        target = confirmed_destinations(db, service, resource, live).get(drive)
        if (not target or target['account'] != account or target['path'] != folder
                or target['account_fingerprint'] != row['account_fingerprint']
                or TransferLinks._account_fingerprint(config, drive, account) != row['account_fingerprint']):
            raise RegistrationRunUnverified('网盘目标或账号无法唯一核对')
        episodes, start = _filters(resource, drive, source)
        total = _registered_total(db, service, resource)
        order = _source_task_order(resource, row, links, live)
        if task_key(current) not in order:
            raise RegistrationRunUnverified('当前任务与登记来源顺序无法核对')
        waiting_scan = bool(uid and schema >= 20 and db.execute('''SELECT 1 FROM registration_initial_scans s
            LEFT JOIN remote_accounts a ON a.service=s.service AND a.account=s.account AND a.drive=s.drive
              AND a.account_fingerprint=s.account_fingerprint
            WHERE s.service=? AND s.task_uid=? AND COALESCE(a.status,'')<>'complete' ''',
            (service, uid)).fetchone())
        alternate_folder = False
        if (schema >= 21 and uid and not target['folder_id'] and generated_default(db, resource, drive, folder)
                and uid == _uid(service, row['work_key'], drive, row['account_fingerprint'], source, folder)):
            alternate_folder = any(path != folder for path, _ in _candidates(
                db, service, resource, drive, account, row['account_fingerprint']))
        resource = {k: resource.get(k) for k in ('id', 'work_key', 'title', 'year', 'season')}
        if target['folder_id']:
            official = db.execute('''SELECT title FROM catalog_titles WHERE service=? AND drive=?
                AND account=? AND folder_id=? AND path=?''',
                (service, drive, account, target['folder_id'], folder)).fetchone()
            if official and official[0]:
                resource['display_title'] = official[0]
        scopes.append({**target, 'service': service, 'resource': resource, 'episodes': episodes, 'total': total,
                       'waiting_initial_scan': waiting_scan, 'alternate_folder': alternate_folder,
                       'source_task_key': task_key(current), 'source_task_order': order,
                       'start_episode': start, 'managed_pattern': _managed_filter(
                           db, service, row, resource, current, episodes, start)})
    first = scopes[0]
    first['alternate_folder'] = any(s['alternate_folder'] for s in scopes)
    if len(scopes) > 1:
        # An older registration can share the same task without listing the new backups.
        orders = [s['source_task_order'] for s in scopes]
        longest = max(orders, key=len)
        if any(tuple(key for key in longest if key in order) != order for order in orders):
            raise RegistrationRunUnverified('多个登记对同一网盘来源的优先顺序不一致')
        first['source_task_order'] = longest
    if any((s['resource']['work_key'], s['resource']['season'], s['episodes'], s['start_episode'],
            s['managed_pattern']) != (first['resource']['work_key'], first['resource']['season'],
            first['episodes'], first['start_episode'], first['managed_pattern']) for s in scopes[1:]):
        raise RegistrationRunUnverified('多个登记对该任务的期数或作品归属不一致')
    if any(s['total'] != first['total'] for s in scopes[1:]):
        first['total'] = None
    return first


def ordered_registration_tasks(tasklist, config, is_time, *, db_path=None, service=None, read_live=None):
    """Expand requested confirmed tasks exactly once per disk, in current registration order.

    Keep independent jobs and the operator's explicitly retried task intact. Only the
    selected task can override its own stored pause. Tokens in the order stamp are
    checked again at dispatch and immediately before each provider write.
    """
    path = db_path or os.environ.get('BINDING_REGISTRATION_DB')
    service = service or os.environ.get('BINDING_REGISTRATION_SERVICE')
    cached = None

    def live():
        nonlocal cached
        if cached is None:
            cached = read_live() if read_live else _live_config(Path(path), service)
        return cached

    selected = []
    available = {task_key(t): t for t in config.get('tasklist', [])}
    for task in tasklist:
        if task.get('shareurl_ban'):
            selected.append((task, None))
            continue
        try:
            scope = registration_run_scope(task, config, db_path=path, service=service, read_live=live)
        except RegistrationRunUnverified:
            # Do not let a failed registration lookup become an independent bulk write.
            selected.append((task, ()))
            continue
        order = scope['source_task_order'] if scope else None
        if scope:
            available[scope['source_task_key']] = task
        selected.append((task, order))
    handled = set()
    for task, order in selected:
        if not order:
            yield task, order
            continue
        if order in handled:
            continue
        handled.add(order)
        siblings = {task_key(t): t for t in live()['tasklist']}
        pending = []
        for key in order:
            saved = siblings.get(key)
            actual = available.get(key, saved)
            if actual is None:
                break
            if actual.get('shareurl_ban') or not is_time(actual):
                continue
            if key not in available:
                # A live enabled task changed after the engine exported its configuration.
                break
            pending.append(actual)
        else:
            for actual in pending:
                yield actual, order
            continue
        yield task, ()
