"""Review one uncertain submission against its original registered destination."""
import re
import sqlite3
from contextlib import closing

from .cas_client import CasClient
from .followup import task_key
from .incremental_journal import incremental_run, transfer_target
from .incremental_selection import _owned, owned_instalments
from .registration_run_guard import RegistrationRunUnverified, registration_run_scope


def pending_transfers(app, service, current):
    with closing(sqlite3.connect(app.web_path)) as db:
        db.row_factory = sqlite3.Row
        pending = db.execute('SELECT * FROM registration_file_transfers WHERE confirmed=0').fetchall()
    if not pending:
        return []
    data = current()
    targets = {}
    for task in data['tasklist']:
        try:
            scope = registration_run_scope(task, data, service=service, db_path=app.web_path, read_live=current)
        except RegistrationRunUnverified:
            continue
        if scope:
            targets.setdefault(transfer_target(scope), scope)
    result = []
    for row in pending:
        scope = targets.get(row['target'])
        if scope:
            resource = scope['resource']
            result.append({'attempt_id': row['attempt_id'], 'task_key': scope['source_task_key'],
                           'work_key': resource['work_key'], 'resource_id': resource['id'],
                           'title': resource.get('display_title') or resource['title'], 'drive': scope['drive'],
                           'path': scope['path'], 'season': row['season'] or None, 'unit': row['unit'],
                           'number': row['number'], 'parts': ''.join(part for i, part in enumerate('上中下')
                                                                   if row['parts'] & (1 << i))})
    return result


def review_transfer(app, payload, *, client_factory=CasClient):
    if (not isinstance(payload, dict) or set(payload) != {'task_key', 'attempt_id', 'confirmed_absent'}
            or type(payload['confirmed_absent']) is not bool
            or not isinstance(payload['task_key'], str) or not re.fullmatch('[a-f0-9]{64}', payload['task_key'])
            or not isinstance(payload['attempt_id'], str) or not re.fullmatch('[a-f0-9]{32}', payload['attempt_id'])):
        raise ValueError('请选择当前待核对的转存记录')
    with app.remote.lock:
        service = app.service_id()
        client = client_factory(*app.credentials())

        def current_scope():
            data = client.read_data()
            matches = [task for task in data['tasklist'] if task_key(task) == payload['task_key']]
            if len(matches) != 1 or service != app.service_id():
                raise ValueError('任务或服务已变化，请刷新任务列表')
            scope = registration_run_scope(matches[0], data, service=service, db_path=app.web_path, read_live=lambda: data)
            if scope is None:
                raise ValueError('这项任务没有当前有效的作品登记')
            return scope

        scope = current_scope()
        with incremental_run(scope, db_path=app.web_path) as journal:
            params = (journal.target, payload['attempt_id'])
            row = journal.db.execute('''SELECT season,unit,number,parts FROM registration_file_transfers
                WHERE target=? AND attempt_id=? AND confirmed=0''', params).fetchone()
            if row is None:
                raise ValueError('待核对记录已变化，请刷新任务列表')
            season, unit, number, mask = row
            own = client.followup_snapshot(scope['account'], scope['path'])
            if (not isinstance(own, dict) or own.get('complete') is not True or own.get('drive_type') != scope['drive']
                    or own.get('account_name') != scope['account'] or not own.get('folder_id')
                    or (scope.get('folder_id') and own['folder_id'] != scope['folder_id'])):
                raise ValueError('无法完整核对原网盘目录')
            _, observed_season, _, uncertain = _owned(scope['resource'], own, scope['path'])
            if season and observed_season and observed_season != season:
                raise ValueError('目录中的季数与这次转存不一致')
            full = []
            inventory = owned_instalments(scope['resource'], own, scope['path'], full_editions=full)
            if current_scope() != scope:
                raise ValueError('核对期间任务或网盘目标发生变化')
            journal.reconcile(inventory, full_editions=full)
            if journal.db.execute('SELECT confirmed FROM registration_file_transfers WHERE target=? AND attempt_id=?',
                                  params).fetchone()[0]:
                return {'status': 'confirmed'}
            if not payload['confirmed_absent']:
                return {'status': 'pending'}
            for s, label, n in uncertain:
                if label == unit and n == number and (not season or not s or s == season):
                    raise ValueError('目录中有疑似同集期文件，请先核实文件归属')
            for s, label, n, parts in inventory:
                if label != unit or n != number or (s and season and s != season):
                    continue
                if not mask or not parts or any(mask & (1 << i) for i, p in enumerate('上中下') if p in parts):
                    raise ValueError('本盘已包含该集期的全部或部分内容，请先核对')
            with journal.db:
                journal.db.execute('DELETE FROM registration_file_transfers WHERE target=? AND attempt_id=? AND confirmed=0',
                                   params)
            return {'status': 'released'}
