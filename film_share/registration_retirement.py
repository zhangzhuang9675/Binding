"""Retire a registration's automation while retaining its files and execution history."""
import json
from . import registration_notice_rechecks as rechecks
from collections import Counter

from .cas_client import CasError
from .followup import association_versions, task_path
from .registration_run_guard import _retired_uid_key, _uid
from .transfer_links import TransferLinks


def retire_tasks(db, service, resource, client_factory, *, removed=None):
    if not service:
        return
    links = db.execute("""SELECT l.*, r.deleted_at FROM transfer_task_links l
        JOIN discovered_resources r ON r.id=l.resource_id WHERE l.service=?""", (service,)).fetchall()
    rid = resource['id']
    owned = [r for r in links if r['resource_id'] == rid and r['work_key'] == resource['work_key']]
    if removed is not None:
        owned = [r for r in owned if (r['drive'], r['share_url']) in removed]
    generated_owners = {_uid(service, r['work_key'], r['drive'], r['account_fingerprint'],
                             r['share_url'], r['save_path']): r for r in owned if r['account_fingerprint']}
    retained = [r for r in links if r['resource_id'] != rid and r['deleted_at'] is None]
    legacy = db.execute("""SELECT account,account_fingerprint,payload FROM followups WHERE service=?
        AND work_key=? AND json_extract(payload,'$.resource.id')=?""", (service, resource['work_key'], rid))
    old_tasks = [(r['account'], r['account_fingerprint'], json.loads(r['payload']).get('task')) for r in legacy]
    if removed is not None:
        old_tasks = [(a, f, t) for a, f, t in old_tasks if t and
                     (TransferLinks._infer_drive(t.get('shareurl')), t.get('shareurl')) in removed]
    previously_confirmed = bool(owned) or any(task for _, _, task in old_tasks)
    if removed is None and not previously_confirmed:
        return
    # A crash may have persisted a generated task before its first association.
    # The same deterministic task can belong to another still-active registration.
    peer_sources = set()
    if removed:
        for (payload,) in db.execute('''SELECT payload FROM discovered_resources WHERE id<>? AND deleted_at IS NULL
                AND json_extract(payload,'$.work_key')=?''', (rid, resource['work_key'])):
            peer = json.loads(payload)
            peer_sources.update((d, u, peer.get(d + '_save_path')) for d, u in removed
                                if u in TransferLinks._resource_urls(peer, d))
    try:
        client = client_factory()
        try:
            snapshot = client.read_data()
        except (CasError, OSError):
            if previously_confirmed:
                raise
            # The removed-source guard still fences any unlinked generated task.
            return
        selected = []
        uids = Counter(t.get('task_uid') for t in snapshot['tasklist'] if t.get('task_uid'))
        for i, task in enumerate(snapshot['tasklist']):
            account, source, path = task.get('account_name'), task.get('shareurl'), task_path(task)
            versions = set(association_versions(task))
            def matches(link):
                return (link['account'] == account and link['save_path'] == path and link['share_url'] == source
                        and link['task_key'] in versions)

            drive = TransferLinks._infer_drive(source)
            fingerprint = TransferLinks._account_fingerprint(snapshot, drive, account)
            original = generated_owners.get(task.get('task_uid'))
            if original and (original['account'], original['account_fingerprint'], original['share_url'],
                             original['save_path']) != (account, fingerprint, source, path):
                raise ValueError('原登记任务的账号、来源或保存目录已变化，请先核对任务归属再移除。')
            if any(d == drive and u == source and (not p or p == path) for d, u, p in peer_sources):
                continue
            if any(link['account_fingerprint'] == fingerprint and link['account'] == account
                   and link['save_path'] == path and link['share_url'] == source for link in retained):
                continue
            exact_link = any(link['account_fingerprint'] == fingerprint and matches(link) for link in owned)
            generated = (uids[task.get('task_uid')] == 1 and any(
                task['task_uid'] == _uid(service, link['work_key'], link['drive'], fingerprint, source, path)
                for link in owned if fingerprint and link['account_fingerprint'] == fingerprint and link['account'] == account
                and link['share_url'] == source and link['save_path'] == path))
            exact_legacy = any(account == a and fingerprint and fingerprint == f and old
                               and versions.intersection(association_versions(old)) for a, f, old in old_tasks)
            recoverable = (removed is not None and (drive, source) in removed and fingerprint
                           and uids[task.get('task_uid')] == 1 and
                           task['task_uid'] == _uid(service, resource['work_key'], drive, fingerprint, source, path))
            if exact_link or generated or exact_legacy or recoverable:
                selected.append(i)
            elif removed is not None and any(link['account'] == account and link['save_path'] == path
                                             and link['share_url'] == source for link in owned):
                raise ValueError('原来源的账号或任务版本已变化，请先核对转存任务后再更改登记。')
        if selected:
            client.retire_registration_tasks(snapshot, selected)
    except (CasError, OSError) as error:
        raise ValueError('未能确认关联转存任务已停止，请在引擎空闲且可用时重试。') from error


def retire_removed_sources(db, service, previous, current, client_factory):
    old_work = previous['work_key']
    rid = previous['id']
    removed = {(d, url) for d in ('baidu', 'quark') for url in TransferLinks._resource_urls(previous, d)
               if old_work != current['work_key'] or url not in TransferLinks._resource_urls(current, d)}
    confirmed = db.execute('SELECT drive,share_url FROM transfer_task_links WHERE resource_id=? AND work_key=?',
                           (rid, old_work))
    removed.update((d, url) for d, url in confirmed if old_work != current['work_key']
                   or url not in TransferLinks._resource_urls(current, d))
    if not removed:
        return
    # Old service identities cannot be retired through the current engine connection.
    for drive, url in removed:
        stored = db.execute("""SELECT DISTINCT service FROM transfer_task_links
            WHERE work_key=? AND resource_id=? AND drive=? AND share_url=?""", (old_work, rid, drive, url))
        if any(s != service for (s,) in stored):
            raise ValueError('原转存服务的任务仍有关联，请切回原服务后更改来源。')
    if service:
        retire_tasks(db, service, previous, client_factory, removed=removed)
        for drive, url in sorted(removed):
            identity = (service, old_work, drive, url)
            links = db.execute("""SELECT task_key,account_fingerprint,save_path FROM transfer_task_links
                WHERE service=? AND work_key=? AND drive=? AND share_url=? AND resource_id=?""", (*identity, rid))
            keys = {''}
            for key, fingerprint, path in links:
                keys.add(key)
                if fingerprint:
                    keys.add(_retired_uid_key(_uid(service, old_work, drive, fingerprint, url, path)))
            db.executemany("""INSERT OR IGNORE INTO retired_registration_sources
                (service,work_key,drive,share_url,task_key) VALUES (?,?,?,?,?)""",
                ((*identity, key) for key in keys))
            db.execute("""DELETE FROM transfer_task_links WHERE service=? AND work_key=? AND drive=?
                AND share_url=? AND resource_id=?""", (*identity, rid))
            db.execute("""UPDATE followups SET status='stopped',
                payload=json_set(payload,'$.registration_source_removed',json('true'))
                WHERE service=? AND work_key=? AND json_extract(payload,'$.resource.id')=?
                  AND json_extract(payload,'$.task.shareurl')=? AND status NOT IN ('completed','stopped')""",
                (service, old_work, rid, url))
    if old_work != current['work_key']:
        stop_delivery(db, previous)


def stop_delivery(db, resource):
    key, rid = resource['work_key'], resource['id']
    db.execute("""UPDATE followups SET status='stopped' WHERE work_key=?
        AND json_extract(payload,'$.resource.id')=? AND status NOT IN ('completed','stopped')""", (key, rid))
    peer = db.execute("""SELECT 1 FROM discovered_resources WHERE deleted_at IS NULL
        AND json_extract(payload,'$.work_key')=? LIMIT 1""", (key,)).fetchone()
    if peer:
        # No previous proof describes the surviving registrations. Keep each
        # unsent group's intent before retiring its old job and revision.
        for sub in db.execute('SELECT * FROM update_subscriptions WHERE work_key=? AND enabled=1', (key,)):
            rechecks.invalidate_scope(db, sub['service'], key, None, sub)
    else:
        db.execute('DELETE FROM registration_notice_rechecks WHERE work_key=?', (key,))
    # Pending content was verified against the previous set of registrations.
    db.execute("""UPDATE delivery_jobs SET status='cancelled',last_error='作品登记已删除'
        WHERE status IN ('pending','failed') AND id IN (SELECT m.job_id FROM update_batch_jobs m
            JOIN update_batches b ON b.id=m.batch_id WHERE b.work_key=?)""", (key,))
    db.execute("""UPDATE update_batches SET status='cancelled'
        WHERE work_key=? AND status='waiting_verification'""", (key,))
    if peer:
        db.execute("UPDATE update_subscriptions SET version=version+1 WHERE work_key=?", (key,))
    else:
        db.execute("""UPDATE update_subscriptions SET enabled=0,status='disabled',version=version+1,
            message='作品登记已删除，群通知已停止' WHERE work_key=?""", (key,))
