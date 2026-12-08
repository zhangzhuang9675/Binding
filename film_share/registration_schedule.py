"""Preserve confirmed ownership across schedule edits and recheck legacy empty-source pauses."""
import os
import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path

from .followup import LEGACY_EMPTY_SOURCE, association_versions, schedule_identity, task_key, task_path
from .transfer_links import TransferLinks


def record_schedule_edits(before, after, *, saved=False):
    db_path = os.environ.get('BINDING_REGISTRATION_DB')
    service = os.environ.get('BINDING_REGISTRATION_SERVICE')
    if not db_path or not service or before.get('tasklist') == after.get('tasklist'):
        return False
    def by_identity(data):
        groups = defaultdict(list)
        for task in data.get('tasklist', ()):
            groups[schedule_identity(task)].append(task)
        return groups
    originals, replacements = by_identity(before), by_identity(after)
    changes = []
    for stamp, old_tasks in originals.items():
        new_tasks = replacements.get(stamp, ())
        if len(old_tasks) != 1 or len(new_tasks) != 1 or old_tasks[0] == new_tasks[0]:
            continue
        old, new = old_tasks[0], new_tasks[0]
        account, url = old.get('account_name'), old.get('shareurl')
        drive = TransferLinks._infer_drive(url)
        if drive is None or not account:
            continue
        fingerprint = TransferLinks._account_fingerprint(before, drive, account)
        if not fingerprint or fingerprint != TransferLinks._account_fingerprint(after, drive, account):
            continue
        # First store an identity valid on either side of the engine commit. A crash
        # between the two databases can then resolve either exact configuration.
        for previous in ((stamp,) if saved else association_versions(old)):
            changes.append((task_key(new) if saved else stamp, service, drive, account, fingerprint,
                            url, task_path(old), previous))
    if changes:
        with closing(sqlite3.connect(Path(db_path).resolve().as_uri() + '?mode=rw', uri=True, timeout=5)) as db, db:
            result = db.executemany('''UPDATE transfer_task_links SET task_key=?
                WHERE service=? AND drive=? AND account=? AND account_fingerprint=?
                  AND share_url=? AND save_path=? AND task_key=?''', changes)
            return bool(result.rowcount)
    return False


def restore_readable_sources(app, client, service, resource, data, readable):
    """Remove only the generated historical pause for a freshly verified registered source."""
    from .registration_run_guard import RegistrationRunUnverified, registration_run_scope
    for task in data['tasklist']:
        if task.get('shareurl_ban') != LEGACY_EMPTY_SOURCE:
            continue
        drive = TransferLinks._infer_drive(task.get('shareurl'))
        account = task.get('account_name')
        fingerprint = TransferLinks._account_fingerprint(data, drive, account)
        if (drive, account, fingerprint, task.get('shareurl')) not in readable:
            continue
        with app.remote.lock:
            if app.service_id() != service or app.resources.get(resource['id'])['updated_at'] != resource['updated_at']:
                return
            try:
                scope = registration_run_scope(task, data, db_path=app.web_path, service=service, read_live=lambda: data)
            except RegistrationRunUnverified:
                continue
            if not scope or scope['resource']['work_key'] != resource['work_key']:
                continue
            client.restore_registration_source(data, task)
            # A second restoration needs a fresh engine revision.
            data = client.read_data()
