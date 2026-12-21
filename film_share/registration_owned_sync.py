"""Verified, per-drive progress in the owner's registered destination folders."""
import json
import logging
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone

from .cas_client import CasClient, CasError
from .incremental_journal import confirm_visible_transfers, transfer_target
from .incremental_selection import owned_instalments
from .registration_destinations import resolve_registration_destinations
from .registration_folder_audit import reconcile_folders
from .registration_lifecycle import DRIVES, registration_drives, registration_lifecycle
from .registration_sync import SYNC_INTERVAL
from .remote_library import service_identity
from .transfer_links import TransferLinks


OWNED_INTERVAL = 5 * 60
READ_ERRORS = (CasError, OSError, ValueError, KeyError, TypeError, sqlite3.Error)


def _scope(row, drive):
    return json.dumps([row.get('work_key'), row.get('year'), row.get('season'),
                       row.get(drive + '_save_path'), row.get(drive + '_folder')], ensure_ascii=False)


def _configuration(read_data):
    try:
        data = read_data()
    except READ_ERRORS:
        return None
    if isinstance(data, dict) and all(isinstance(data.get(key), list) and all(
            isinstance(item, dict) for item in data[key]) for key in ('accounts', 'tasklist')):
        return data
    return None


def _account_replaced(data, target):
    if data is None:
        return False
    matching = [a for a in data['accounts'] if a.get('name') == target['account']]
    if len(matching) != 1 or matching[0].get('drive_type', 'quark') != target['drive']:
        return True
    # A temporarily disabled account may recover. A different login cannot
    # inherit a count just because it reuses the same account label.
    version = TransferLinks._account_fingerprint(data, target['drive'], target['account'])
    return bool(version and version != target['account_fingerprint'])


def _observation(row, client, target):
    snapshot = client.registration_snapshot(target['account'], target['path'])
    if (not isinstance(snapshot, dict) or snapshot.get('complete') is not True
            or snapshot.get('account_name') != target['account'] or snapshot.get('drive_type') != target['drive']):
        return None
    folder = snapshot.get('folder_id')
    empty = {'kind': 'empty', 'count': 0, 'latest': None, 'parts': [], 'season': row.get('season')}
    if (not target['folder_id'] and folder is None and snapshot.get('confirmed_absent') is True
            and snapshot.get('files') == []):
        return {**empty, '_absent': True}
    if not isinstance(folder, str) or folder in ('', '/', '0') or (target['folder_id'] and folder != target['folder_id']):
        return None
    full = []
    unresolved = set()
    items = owned_instalments(row, snapshot, target['path'], full_editions=full, unresolved=unresolved)
    if items is None or (not items and unresolved):
        return {'_unrecognized': True}
    inventory = {'folder_id': folder, 'instalments': items}
    if full:
        inventory['full'] = full
    if unresolved:
        inventory['partial'] = True
    if not items:
        return {**empty, '_inventory': inventory}
    numbers = {n for _, _, n, _ in items}
    latest = max(numbers)
    parts = {p for _, _, n, split in items if n == latest for p in split}
    season, unit = items[0][:2]
    return {'kind': 'episode' if unit == '集' else 'issue', 'count': len(numbers), 'latest': latest,
            'parts': [p for p in '上中下' if p in parts], 'season': season, '_inventory': inventory}


class RegistrationOwnedSync:
    def __init__(self, app, client_factory=CasClient):
        self.app = app
        self.client_factory = client_factory

    def _read(self, service, rows, read_data, *, checked_since=None):
        checks = {row['id']: {drive: {'status': 'pending'} for drive in registration_drives(row)} for row in rows}
        if not rows or not service:
            return {}, {}, checks
        indexed = {row['id']: row for row in rows}
        with closing(self.app.resources.connect()) as db:
            records = db.execute('''SELECT * FROM registration_owned_sync WHERE service=?
                AND resource_id IN (SELECT value FROM json_each(?))''',
                (service, json.dumps(list(indexed)))).fetchall()
        data = _configuration(read_data) if records else None
        resolved = {}
        projected = {}
        inventories = {}
        for record in records:
            rid, drive = record['resource_id'], record['drive']
            row = indexed[rid]
            if record['scope'] != _scope(row, drive):
                continue
            current = None
            old = json.loads(record['target']) if record['target'] else None
            check = checks[rid].get(drive, {})
            if data is not None:
                if rid not in resolved:
                    try:
                        resolved[rid] = resolve_registration_destinations(self.app, service, row, data)
                    except READ_ERRORS:
                        resolved[rid] = None
                if resolved[rid] is not None:
                    current = resolved[rid].get(drive)
                    if not current:
                        check['status'] = 'unbound'
                if (current and old != current) or (old and _account_replaced(data, old)):
                    continue
            if check.get('status') != 'unbound':
                check['status'] = 'unavailable'
            progress = json.loads(record['progress'] or '{}')
            coverage = progress.pop('_inventory', None)
            absent = progress.pop('_absent', False)
            unrecognized = progress.pop('_unrecognized', False)
            if 'kind' in progress and record['observed_at']:
                projected.setdefault(rid, {})[drive] = {**progress, 'observed_at': record['observed_at']}
            if checked_since is not None and record['checked_at'] < checked_since:
                continue
            if not current or current != old:
                continue
            if record['resource_version'] != row['updated_at'] or record['next_check'] <= time.time():
                check['status'] = 'pending'
                continue
            if unrecognized:
                check['reason'] = 'unrecognized'
                continue
            if coverage is not None:
                inventories.setdefault(rid, {})[drive] = {
                    **coverage, 'target': current,
                    'observed_at': datetime.fromtimestamp(record['checked_at'], timezone.utc).isoformat(timespec='seconds'),
                    'checked_at': record['checked_at']}
            if (coverage is not None or absent) and 'kind' in progress:
                status = 'partial' if coverage and coverage.get('partial') else 'verified'
                check.update(status=status, instalments=coverage['instalments'] if coverage else [])
        return projected, inventories, checks

    def project(self, service, rows, read_data):
        return self._read(service, rows, read_data)[0]

    def inventories(self, service, rows, data, *, with_checks=False):
        """Internal scan evidence for the same current account, directory and registration."""
        _, inventories, checks = self._read(service, rows, lambda: data)
        return (inventories, checks) if with_checks else inventories

    def project_all(self, service, rows, read_data, source_progress, *, with_checks=False, checked_since=None):
        visible, inventories, checks = self._read(service, rows, read_data, checked_since=checked_since)
        lifecycles = {row['id']: registration_lifecycle(row, source_progress.get(row['id'], {}),
                      inventories.get(row['id'], {})) for row in rows}
        return (visible, lifecycles, checks) if with_checks else (visible, lifecycles)

    def lifecycles(self, service, rows, read_data, source_progress):
        return self.project_all(service, rows, read_data, source_progress)[1]

    def cycle(self, halt=None, *, resource_ids=None, force=False):
        credentials = self.app.credentials()
        service = service_identity(*credentials)
        if not service:
            return
        with closing(self.app.resources.connect()) as db:
            previous = {(r['resource_id'], r['drive']): r for r in db.execute(
                'SELECT * FROM registration_owned_sync WHERE service=?', (service,))}
        client = None
        data = None
        for row in self.app.resources.all():
            if resource_ids is not None and row['id'] not in resource_ids:
                continue
            if (halt and halt.is_set()) or self.app.credentials() != credentials:
                break
            due = []
            for drive in DRIVES:
                prior = previous.get((row['id'], drive))
                if (force or not prior or prior['resource_version'] != row['updated_at']
                        or time.time() >= prior['next_check']
                        or (prior['observed_at'] and prior['next_check'] - prior['checked_at'] > OWNED_INTERVAL + 60)):
                    due.append(drive)
            if not due:
                continue
            if client is None:
                client = self.client_factory(*credentials)
                data = _configuration(client.read_data)
            for drive in due:
                if not data or drive not in registration_drives(row):
                    continue
                try:
                    if reconcile_folders(self.app, client, service, row, drive, data):
                        row = self.app.resources.get(row['id'])
                        data = _configuration(client.read_data)
                except READ_ERRORS:
                    logging.getLogger(__name__).info('登记 #%s 的 %s 目标目录等待下次核对', row['id'], drive)
                    data = _configuration(client.read_data)
            try:
                targets = resolve_registration_destinations(self.app, service, row, data) if data is not None else {}
            except READ_ERRORS:
                data = None
                targets = {}
            for drive in due:
                if (halt and halt.is_set()) or self.app.credentials() != credentials:
                    return
                target = targets.get(drive)
                started = time.time()
                value = None
                attempt_ids = []
                if target:
                    journal_target = transfer_target({**target, 'service': service, 'resource': row})
                    with closing(self.app.resources.connect()) as db:
                        attempt_ids = [r[0] for r in db.execute("""SELECT attempt_id FROM registration_file_transfers
                            WHERE target=? AND confirmed=0 AND attempt_id<>''""", (journal_target,))]
                    try:
                        value = _observation(row, client, target)
                    except READ_ERRORS:
                        logging.getLogger(__name__).info('登记 #%s 的 %s 目录暂时无法核对', row['id'], drive)
                    # A task, selected folder or account can be replaced during listing.
                    # Compare the live identity even when listing produced no usable number.
                    try:
                        data = _configuration(client.read_data)
                        targets = resolve_registration_destinations(self.app, service, row, data)
                    except READ_ERRORS:
                        targets = {}
                        data = None
                    current = targets.get(drive)
                    if current != target:
                        target, value = current, None
                if (halt and halt.is_set()) or self.app.credentials() != credentials:
                    return
                self._save(service, row, drive, started, target, value, data, attempt_ids)

    def _save(self, service, row, drive, started, target, value, data, attempt_ids=()):
        now = time.time()
        scope = _scope(row, drive)
        target_json = json.dumps(target, sort_keys=True) if target else None
        with closing(self.app.resources.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            active = db.execute('SELECT updated_at FROM discovered_resources WHERE id=? AND deleted_at IS NULL',
                                (row['id'],)).fetchone()
            if not active or active[0] != row['updated_at']:
                return
            key = (service, row['id'], drive)
            old = db.execute('SELECT * FROM registration_owned_sync WHERE service=? AND resource_id=? AND drive=?',
                             key).fetchone()
            if old and old['checked_at'] > started:
                return
            if attempt_ids and target and value and (inventory := value.get('_inventory')):
                journal_target = transfer_target({**target, 'service': service, 'resource': row})
                confirm_visible_transfers(db, journal_target, inventory['instalments'],
                                          full_editions=inventory.get('full', ()), attempt_ids=attempt_ids)
            stamp = progress = None
            if value is not None and 'kind' in value:
                stamp = datetime.fromtimestamp(now, timezone.utc).isoformat(timespec='seconds')
                progress = json.dumps(value, ensure_ascii=False)
            else:
                # A failed scan can retain the last display count, never its
                # authorization to send or a previous scan's failure reason.
                display = {}
                if (old and old['scope'] == scope and old['target'] and (target is None or old['target'] == target_json)
                        and not _account_replaced(data, json.loads(old['target']))):
                    target_json, stamp = old['target'], old['observed_at']
                    display = {k: v for k, v in json.loads(old['progress'] or '{}').items() if not k.startswith('_')}
                display.update(value or {})
                progress = json.dumps(display, ensure_ascii=False) if display else None
            unbound = data is not None and not target_json and drive not in registration_drives(row)
            next_check = now + (SYNC_INTERVAL if unbound else OWNED_INTERVAL)
            if old and (scope, target_json, progress) == (old['scope'], old['target'], old['progress']):
                db.execute('''UPDATE registration_owned_sync SET resource_version=?,checked_at=?,
                    next_check=?,observed_at=? WHERE service=? AND resource_id=? AND drive=?''',
                    (row['updated_at'], started, next_check, stamp, *key))
                return
            db.execute('''INSERT OR REPLACE INTO registration_owned_sync
                (service,resource_id,drive,scope,target,resource_version,checked_at,next_check,observed_at,progress)
                VALUES (?,?,?,?,?,?,?,?,?,?)''', (*key, scope, target_json, row['updated_at'], started,
                next_check, stamp, progress))
