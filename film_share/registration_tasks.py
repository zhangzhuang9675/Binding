"""Materialize saved registration sources as engine tasks without dispatching a run."""
import sqlite3
from collections import defaultdict
from contextlib import closing
from uuid import NAMESPACE_URL, uuid5

from .cas_client import CasError
from .followup import task_key, task_path
from .remote_library import account_fingerprint


def _read_back(tasks, expected, created):
    if not created:
        return [t for t in tasks if t == expected]
    return [t for t in tasks if t.get('task_uid') == expected['task_uid']
            and all(t.get(k) == v for k, v in expected.items())]


def register_tasks(app, resource, settings, client):
    work, identifier = resource['work_key'], resource['id']
    service = app.service_id()
    with closing(app.resources.connect()) as db:
        account_rows = db.execute('SELECT * FROM remote_accounts WHERE service=? AND present=1 AND linked=1 AND enabled=1',
                                  (service,)).fetchall()
        links = db.execute('SELECT * FROM transfer_task_links WHERE service=?', (service,)).fetchall()
    drives = [drive for drive in ('baidu', 'quark') if app.transfer_links._resource_urls(resource, drive)]
    if not any(row['drive'] in drives for row in account_rows):
        return {'items': [{'drive': drive, 'status': 'review', 'reason': '请先关联并启用该网盘的账号'}
                          for drive in drives]}
    data = client.read_data()
    candidates = app._work_task_candidates(resource, data=data)
    accounts = []
    for row in account_rows:
        live = [a for a in data['accounts'] if a.get('name') == row['account']]
        if (len(live) == 1 and live[0].get('enabled', True) and live[0].get('drive_type', 'quark') == row['drive']
                and account_fingerprint(live[0]) == row['account_fingerprint']):
            accounts.append(dict(row))
    identities = {a['account']: a['account_fingerprint'] for a in accounts}
    settings = dict(settings)
    for drive in ('baidu', 'quark'):
        available = [a['account'] for a in accounts if a['drive'] == drive]
        urls = app.transfer_links._resource_urls(resource, drive)
        confirmed = {r['account'] for r in links if r['resource_id'] == identifier and r['work_key'] == work
                     and r['drive'] == drive and r['share_url'] in urls}
        if len(confirmed) == 1:
            settings[drive + '_account'] = next(iter(confirmed))
        elif not settings.get(drive + '_account') and len(available) == 1:
            settings[drive + '_account'] = available[0]
    formal_title, title_error = app._display_title(work, resource['title'])
    if title_error:
        raise ValueError(title_error)
    plan = app.resources.plan(identifier, settings, accounts, confirmed=app._associated_folders(service, work),
                              formal_title=formal_title, registration=True)
    items = [{'drive': row['drive'], 'status': 'review', 'reason': row['reason']} for row in plan['blocked']]
    selected, additions = [], []
    filters = defaultdict(set)
    for draft in plan['tasks']:
        task = draft['payload']
        filters[(draft['drive'], task['shareurl'])].add(task['pattern'])
    for draft in plan['tasks']:
        drive, payload = draft['drive'], draft['payload']
        source, account = payload['shareurl'], payload['account_name']
        evidence = [r for r in links if r['resource_id'] == identifier and r['work_key'] == work
                    and r['drive'] == drive and r['share_url'] == source]
        if evidence and not resource.get(drive + '_save_path') and len({r['save_path'] for r in evidence}) == 1:
            payload['savepath'] = evidence[0]['save_path']
        path = payload['savepath']
        if draft['requested_episodes']:
            payload['update_subdir'] = '(?!)'
        uid = str(uuid5(NAMESPACE_URL, '\0'.join((service, work, drive, identities[account], source, path))))
        row = {'drive': drive, 'source_index': draft['source_order'], 'source_priority': draft['source_priority'],
               'status': 'review'}
        items.append(row)
        same_target = [t for t in data['tasklist'] if t.get('shareurl') == source and task_path(t) == path]
        matches = [t for t in same_target if t.get('account_name') == account]
        others = [r for r in links if r['work_key'] != work and r['account'] == account and r['save_path'] == path]
        # The bundled store falls back to URL + path when adding a task. A
        # conflicting account there could otherwise replace an existing row.
        if len(filters[drive, source]) > 1 or len(matches) > 1 or (same_target and not matches) or others:
            row['reason'] = '来源的集数筛选、任务或目标目录存在冲突，请核对'
            continue
        if matches:
            task = matches[0]
            key = task_key(task)
            matching = [c for c in candidates if c.get('drive') == drive and c.get('source_url') == source
                        and c.get('task_key') == key and c.get('index') is not None]
            same_version = (len(evidence) == 1 and evidence[0]['task_key'] in app.transfer_links._association_versions(task)
                            and evidence[0]['account_fingerprint'] == identities[account])
            trusted = (len(matching) == 1 and matching[0].get('match_reason') != 'confirmed_stale'
                       and not matching[0].get('review_reason') and
                       (not matching[0].get('needs_review') or matching[0].get('match_reason') in
                        ('source_url', 'confirmed_folder', 'source_and_account', 'submission', 'confirmed')))
            # A process can stop after saving the engine batch but before
            # linking all its sources. A confirmed sibling can hide this task
            # from candidate suggestions. Recover the exact saved configuration.
            if not matching and task.get('task_uid') == uid and all(task.get(k) == v for k, v in payload.items()):
                trusted = True
            if (task.get('account_name') != account or (evidence and not same_version)
                    or (not same_version and not trusted)
                    or (draft['requested_episodes'] and task.get('pattern') != payload['pattern'])
                    or (draft['start_episode'] != app.transfer_links._task_summary(task, None)['start_episode'])):
                row['reason'] = '已有任务的账号、版本或集数筛选需要核对'
                continue
            selected.append((row, task, False))
            continue
        if evidence or any(t.get('shareurl') == source and t.get('account_name') in (account, '', 'auto', None)
                           for t in data['tasklist']):
            row['reason'] = '原关联任务已删除或目标已变化，请核对已有任务'
            continue
        sibling_sources = {s for (d, s) in filters if d == drive}
        known = {r['task_key'] for r in links if r['work_key'] == work and r['account'] == account}
        if any(task_path(t) == path and t.get('account_name') in (account, '', 'auto', None)
               and t.get('shareurl') not in sibling_sources and task_key(t) not in known for t in data['tasklist']):
            row['reason'] = '目标目录已有其他转存任务，请核对'
            continue
        previous = next((t for t in additions if t['shareurl'] == source and t['account_name'] == account
                         and t['savepath'] == path), None)
        if previous:
            items.pop()  # Identical repeated source in one registration.
            continue
        payload['task_uid'] = uid
        if data.get('task_plugins_config_default'):
            payload['addition'] = data['task_plugins_config_default']
        additions.append(payload)
        selected.append((row, payload, True))
    if additions:
        # Set the gate before publishing any task. A completed scan releases it;
        # the user's weekday settings always remain their own.
        with closing(app.resources.connect()) as db, db:
            for summary, task, created in selected:
                if not created:
                    continue
                account = task['account_name']
                inserted = db.execute('''INSERT OR IGNORE INTO registration_initial_scans
                    (service,drive,account,account_fingerprint,task_uid)
                    SELECT service,drive,account,account_fingerprint,? FROM remote_accounts WHERE
                    service=? AND account=? AND account_fingerprint=? AND status<>'complete' ''',
                    (task['task_uid'], service, account, identities[account]))
                if inserted.rowcount:
                    summary['reason'] = '等待网盘首次完整同步，完成后自动按计划转存'
        try:
            client.append_registration_tasks(data, additions)
        except CasError:
            # A lost acknowledgement can still mean the engine committed. Read
            # back the exact UID before establishing any association.
            pass
    current = client.read_data() if additions else data
    for row, expected, created in selected:
        matches = _read_back(current['tasklist'], expected, created)
        if len(matches) != 1:
            row['reason'] = '引擎尚未确认保存这项任务，请重新核对'
            continue
        task = matches[0]
        try:
            app.transfer_links.confirm(identifier, work, task, task_key(task),
                                       expected_account_fingerprint=identities[task['account_name']])
        except (CasError, ValueError):
            row['reason'] = '任务版本或账号已经变化，请核对关联'
        else:
            row['status'] = 'created' if created else 'existing'
            row['task_key'] = task_key(task)
    return {'items': items}


def track_confirmed_tasks(app, resource, client, *, selected=None, target=None):
    """Enroll only current, previously confirmed scheduled tasks. Never submit a transfer."""
    if resource['analysis']['recommendation'] != 'watch':
        return []
    drives = [drive for drive in ('baidu', 'quark') if resource.get(drive + '_url')]
    if selected is not None:
        drives = list(dict.fromkeys(selected.values()))
    if not drives:
        return []

    def issue(drive, reason):
        return {'drive': drive, 'registered': False, 'reason': reason}

    if resource['season'] is None:
        return [issue(drive, '请在作品登记中填写季数，以便核对实际集数') for drive in drives]
    service = app.service_id()
    try:
        data = client.read_data()
        group = app.transfer_links.current_for_resources(service, [resource], lambda: data)[resource['id']]
    except (CasError, OSError, ValueError, sqlite3.Error):
        return [issue(drive, '暂时无法核对当前任务，请检查转存服务后重试') for drive in drives]
    indices = {task_key(task): index for index, task in enumerate(data['tasklist']) if isinstance(task, dict)}
    registration_options = {'total_episodes': resource['analysis']['total_episodes']}
    if target is not None:
        key = target['task_key']
        matches = [link for link in group['tasks'] if link['task_key'] == key]
        if indices.get(key) != target['task_index'] or len(matches) != 1:
            raise ValueError('所选任务已变化或未明确关联到本登记，请重新核对')
        selected = {key: matches[0]['drive']}
        registration_options.update({k: target[k] for k in ('total_episodes', 'series_completed') if k in target})
    reports = []
    found = set()
    for link in group['tasks']:
        drive, key = link['drive'], link['task_key']
        if selected is not None and key not in selected:
            continue
        found.add((drive, key))
        index = indices[key]
        task = data['tasklist'][index]
        identity = app.transfer_links._account_fingerprint(data, drive, task.get('account_name'))
        try:
            enrolled = app.followups.register({
                'resource_id': resource['id'], 'task_index': index, 'task_key': key,
                **registration_options},
                confirmed_identity=(service, resource['work_key'], identity), client=client,
                use_registration_total=target is None or 'total_episodes' not in target)
            reports.append({'drive': drive, **enrolled})
        except ValueError as error:
            reports.append(issue(drive, str(error)))
        except (CasError, OSError, sqlite3.Error):
            reports.append(issue(drive, '追更服务暂时无法核对，请稍后在作品登记中重试'))
    missing = ([drive for key, drive in selected.items() if (drive, key) not in found] if selected is not None
               else [drive for drive in drives if drive not in {d for d, _ in found}])
    reports.extend(issue(drive, '尚无可核对的已关联任务，请检查当前来源、账号和目录') for drive in missing)
    return reports
