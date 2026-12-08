"""Reverify an outstanding update for the groups which have not received it."""
import hashlib
import json
from collections import defaultdict

from .transfer_links import TransferLinks


def prepare(db):
    if 'registration_scope' not in {r['name'] for r in db.execute('PRAGMA table_info(update_batches)')}:
        db.execute("ALTER TABLE update_batches ADD COLUMN registration_scope TEXT NOT NULL DEFAULT ''")
    if 'full_instalments' not in {r['name'] for r in db.execute('PRAGMA table_info(update_batches)')}:
        db.execute("ALTER TABLE update_batches ADD COLUMN full_instalments TEXT NOT NULL DEFAULT '[]'")
    db.execute("""CREATE TABLE IF NOT EXISTS registration_notice_rechecks (
        service TEXT NOT NULL, work_key TEXT NOT NULL, group_id INTEGER NOT NULL,
        season INTEGER NOT NULL, unit TEXT NOT NULL, number INTEGER NOT NULL, part TEXT NOT NULL,
        PRIMARY KEY(service,work_key,group_id,season,unit,number,part))""")


def registration_scope(db, service, work_key, rows):
    # Priorities, editorial titles and refresh timestamps do not change what a
    # queued message promises. Drive, confirmed target or source edits do.
    scopes = []
    for row in sorted(rows, key=lambda r: r['id']):
        drives = [[d, sorted(urls), row.get(d + '_save_path'), row.get(d + '_folder')]
                  for d in ('baidu', 'quark') if (urls := TransferLinks._resource_urls(row, d))]
        scopes.append([row['id'], row.get('year'), row.get('season'), drives])
    links = [tuple(link) for link in db.execute("""SELECT DISTINCT l.resource_id,l.drive,l.account,
        l.account_fingerprint,l.save_path,l.share_url FROM transfer_task_links l
        JOIN discovered_resources r ON r.id=l.resource_id
        WHERE l.service=? AND l.work_key=? AND r.deleted_at IS NULL AND json_extract(r.payload,'$.work_key')=?
        ORDER BY 1,2,3,4,5,6""", (service, work_key, work_key))]
    targets = [tuple(target) for target in db.execute("""SELECT s.resource_id,s.drive,
        json_extract(s.target,'$.account'),json_extract(s.target,'$.account_fingerprint'),
        json_extract(s.target,'$.path'),json_extract(s.progress,'$._inventory.folder_id')
        FROM registration_owned_sync s WHERE service=? AND s.target IS NOT NULL
        AND s.resource_id IN (SELECT value FROM json_each(?)) ORDER BY 1,2""",
        (service, json.dumps([r['id'] for r in rows])))]
    return hashlib.sha256(json.dumps([scopes, links, targets], ensure_ascii=False).encode()).hexdigest()


def _outstanding(db, service, key):
    return db.execute("""SELECT j.id,j.group_id,j.subscription_version,b.registration_scope,b.instalments
        FROM update_batches b JOIN update_batch_jobs m ON m.batch_id=b.id JOIN delivery_jobs j ON j.id=m.job_id
        WHERE b.service=? AND b.work_key=? AND b.instalments!='[]' AND j.status IN ('pending','failed')""",
        (service, key)).fetchall()


def _items(encoded):
    return {(s, u, n, p) for s, u, n, parts in json.loads(encoded) for p in parts or ('',)}


def _item_args(service, key, group, items):
    return [(service, key, group, s or 0, u, n, p) for s, u, n, p in items]


def remember(db, service, key, group, items):
    db.executemany('INSERT OR IGNORE INTO registration_notice_rechecks VALUES (?,?,?,?,?,?,?)',
                   _item_args(service, key, group, items))


def forget(db, service, key, group, items):
    db.executemany("""DELETE FROM registration_notice_rechecks
        WHERE service=? AND work_key=? AND group_id=? AND season=? AND unit=? AND number=? AND part=?""",
        _item_args(service, key, group, items))


def _remembered(db, service, key):
    groups = defaultdict(set)
    for g, s, u, n, p in db.execute("""SELECT group_id,season,unit,number,part FROM registration_notice_rechecks
            WHERE service=? AND work_key=?""", (service, key)):
        groups[g].add((s or None,u,n,p))
    return groups


def clear(db, service, key):
    db.execute('DELETE FROM registration_notice_rechecks WHERE service=? AND work_key=?', (service, key))


def _cancel(db, job_id):
    db.execute("""UPDATE delivery_jobs SET status='cancelled',last_error='登记或通知设置已变化，按当前设置重新核对',
        updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=? AND status IN ('pending','failed')""", (job_id,))


def reconfigure(db, service, key, old, groups, urls, version):
    remaining = set(groups)
    added = remaining - set(json.loads(old['group_ids']))
    same_links = json.loads(old['urls']) == urls
    waiting = _remembered(db, service, key)
    for job in _outstanding(db, service, key):
        g = job['group_id']
        waiting[g].update(_items(job['instalments']))
        if g not in remaining or not same_links:
            _cancel(db, job['id'])
        elif str(old['version']) == job['subscription_version']:
            db.execute('UPDATE delivery_jobs SET subscription_version=? WHERE id=?', (str(version), job['id']))
    # A new recipient inherits only updates still awaiting delivery. Finished
    # or uncertain deliveries by themselves never start a replay of history.
    outstanding = set().union(*waiting.values())
    clear(db, service, key)
    for g in remaining:
        remember(db, service, key, g, outstanding if g in added else waiting[g])


def invalidate_scope(db, service, key, scope, sub):
    groups = set(json.loads(sub['group_ids']))
    for job in _outstanding(db, service, key):
        if job['registration_scope'] != scope:
            if job['group_id'] in groups and job['subscription_version'] == str(sub['version']):
                remember(db, service, key, job['group_id'], _items(job['instalments']))
            _cancel(db, job['id'])


def cancel_for_recheck(db, service, key, job, instalments):
    if job['status'] in ('pending','failed'):
        remember(db, service, key, job['group_id'], _items(instalments))
        _cancel(db, job['id'])


def wanted(db, service, key):
    groups = _remembered(db, service, key)
    if groups:
        # Sent, unknown and in-flight rows can never be reissued. Existing
        # pending/failed rows already have their own dispatch/retry path.
        rows = db.execute("""SELECT j.group_id,b.instalments,b.full_instalments FROM update_batches b JOIN update_batch_jobs m
            ON m.batch_id=b.id JOIN delivery_jobs j ON j.id=m.job_id WHERE b.service=? AND b.work_key=?
            AND b.instalments!='[]' AND j.status!='cancelled' AND j.group_id IN (SELECT value FROM json_each(?))""",
            (service, key, json.dumps(list(groups))))
        for g, encoded, full in rows:
            whole = _items(full)
            covered = (groups[g] & _items(encoded)) | {i for i in groups[g] if (*i[:3], '') in whole}
            if covered:
                groups[g] -= covered
                forget(db, service, key, g, covered)
    return groups
