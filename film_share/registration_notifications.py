"""Registration-backed notification selection, baseline tracking and all-drive delivery."""
import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone

from .cas_client import CasError
from .registration_coverage import common_items, covered_item
from .registration_lifecycle import NAMES, registration_drives
from . import registration_notice_rechecks as rechecks
from .resources import Resources
from .transfer_links import TransferLinks

DRIVES = ('baidu', 'quark')


def identities(values):
    result = set()
    for season, unit, number, parts in values:
        if ((season is not None and (type(season) is not int or season < 1))
                or unit not in ('集', '期') or type(number) is not int or number <= 0
                or not isinstance(parts, list) or any(part not in ('上', '中', '下') for part in parts)):
            raise ValueError('集期身份不完整')
        for part in parts or ['']:
            result.add((season, unit, number, part))
    return result


def serial(items):
    return [[s, unit, n, [part] if part else []] for s, unit, n, part in
            sorted(items, key=lambda i: (i[0] or 0, i[1], i[2], ('', '上', '中', '下').index(i[3])))]


def notice_text(title, items, drives, full=()):
    labels = [f'{f"第{s}季" if s else ""}第{n}{unit}' + (
        '（完整版）' if not parts and (s, unit, n, '') in full else ''.join(parts))
        for s, unit, n, parts in serial(items)]
    lines = [f'《{title}》更新通知', '网盘已确认新增：' + '、'.join(labels)]
    for drive in drives:
        label = '百度网盘' if drive['drive'] == 'baidu' else '夸克网盘'
        lines.append(f'{label}：{drive["url"]}')
    lines.append('核对时间：' + datetime.now(timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M:%S') + '（北京时间）')
    return '\n'.join(lines)


def version(rows):
    return sorted((r['id'], r['updated_at']) for r in rows)


class RegistrationNotifications:
    def __init__(self, notices, inventories):
        self.notices = notices
        self.inventories = inventories

    def rows(self, work_key=None, db=None):
        if db is None:
            with closing(self.notices.connect()) as conn:
                return self.rows(work_key, conn)
        where = 'deleted_at IS NULL'
        args = ()
        if work_key is not None:
            where += " AND json_extract(payload,'$.work_key')=?"
            args = (work_key,)
        return [Resources._row(r) for r in db.execute(
            'SELECT * FROM discovered_resources WHERE ' + where + ' ORDER BY updated_at DESC,id DESC', args)]

    def read(self, service, rows, reader=None, *, with_checks=False):
        inventories, checks = {}, {}
        try:
            result = (reader or self.inventories)(service, rows) if rows else {}
            if isinstance(result, tuple):
                result, checks = result
            if isinstance(result, dict):
                inventories = result
        except (CasError, OSError, ValueError, sqlite3.Error):
            pass
        return (inventories, checks) if with_checks else inventories

    @staticmethod
    def targets(rows, inventories):
        claims = defaultdict(list)
        for row in rows:
            for drive in registration_drives(row):
                claims[drive].append(row)
        observed = {}
        for drive, members in claims.items():
            readings = [inventories.get(row['id'], {}).get(drive) for row in members]
            if not all(readings):
                continue
            first = readings[0]
            target = first['target']
            if (not first['folder_id'] or target.get('drive') != drive or
                    any(r['target'] != target or r['folder_id'] != first['folder_id'] for r in readings)):
                continue
            # Multiple registrations can represent the same work and folder.
            # Use only identities independently recognized by every such observation.
            evidence = [{'items': identities(r['instalments']), 'full': identities(r.get('full', []))}
                        for r in readings]
            common = common_items(evidence)
            full = set.intersection(*(obs['full'] for obs in evidence))
            observed[drive] = {'target':target, 'folder_id':first['folder_id'], 'resource':members[0],
                               'source_urls':sorted(set.union(*(TransferLinks._resource_urls(row, drive) for row in members))),
                               'items': common, 'full': full, 'checked_at': min(r['checked_at'] for r in readings)}
        return sorted(claims), observed

    @staticmethod
    def _waiting_status(drives, observed, checks, baselines):
        if drives and set(observed) == set(drives) == set(baselines):
            return 'waiting_update', '等待各启用网盘存齐同一集、期或分段'
        issues = []
        for drive in drives:
            if drive in observed:
                continue
            readings = [item[drive] for item in checks.values() if drive in item]
            if any(r['status'] == 'unbound' for r in readings):
                issues.append(NAMES[drive] + '网盘未匹配到唯一有效目录，请在作品登记中核对关联任务、账号和保存目录')
            elif any(r.get('reason') == 'unrecognized' for r in readings):
                issues.append(NAMES[drive] + '网盘无法确认集期，请核对登记季数和文件名，检查是否混用了带季数和不带季数的编号')
        if issues:
            return 'needs_review', '。'.join(issues)
        return 'waiting_baseline', '等待所有启用网盘完成目录核对'

    def works(self, service, work_key=None):
        rows = self.rows(work_key)
        inventories = self.read(service, rows)
        grouped = defaultdict(list)
        for row in rows:
            grouped[row['work_key']].append(row)
        works = {}
        for key, members in grouped.items():
            work = {f: members[0][f] for f in ('work_key','title','year','season')}
            drives, observations = self.targets(members, inventories)
            details = []
            for drive in drives:
                observation = observations.get(drive)
                target = observation['target'] if observation else {}
                items = serial(observation['items']) if observation else []
                details.append({'drive': drive, 'account': target.get('account',''), 'path': target.get('path',''),
                                'baseline_ready': bool(observation), 'instalments': items,
                                'episodes': sorted({n for _,u,n,_ in items if u == '集'})})
            works[key] = {**work, 'drives':details}
        return works

    @staticmethod
    def prepare_db(db):
        rechecks.prepare(db)
        db.execute("""CREATE TABLE IF NOT EXISTS registration_notice_progress (
            service TEXT NOT NULL, work_key TEXT NOT NULL, roster TEXT NOT NULL,
            baselines TEXT NOT NULL, announced TEXT NOT NULL DEFAULT '[]', PRIMARY KEY(service,work_key))""")
        if 'baseline_after' not in {r['name'] for r in db.execute('PRAGMA table_info(registration_notice_progress)')}:
            db.execute('ALTER TABLE registration_notice_progress ADD COLUMN baseline_after REAL NOT NULL DEFAULT 0')
        if 'announced_full' not in {r['name'] for r in db.execute('PRAGMA table_info(registration_notice_progress)')}:
            db.execute("ALTER TABLE registration_notice_progress ADD COLUMN announced_full TEXT NOT NULL DEFAULT '[]'")
        # Old queued messages used the first disk with coverage. They cannot
        # satisfy today's all-drive requirement, even when their revision matches.
        db.execute("""UPDATE delivery_jobs SET status='cancelled',last_error='通知切换为按登记网盘共同核对'
            WHERE status IN ('pending','failed') AND id IN
            (SELECT m.job_id FROM update_batch_jobs m JOIN update_batches b ON b.id=m.batch_id WHERE b.instalments='[]')""")
        db.execute("UPDATE update_batches SET status='cancelled' WHERE instalments='[]' AND status='waiting_verification'")

    @staticmethod
    def reset(db, service, work_key):
        rechecks.clear(db, service, work_key)
        db.execute("UPDATE registration_notice_progress SET roster='',baselines='{}' WHERE service=? AND work_key=?",
                   (service,work_key))

    @staticmethod
    def _baseline(db, service, key, drives, observations, baseline_after=None):
        roster = json.dumps(drives)
        previous = db.execute('SELECT * FROM registration_notice_progress WHERE service=? AND work_key=?',
                              (service, key)).fetchone()
        cutoff = baseline_after if baseline_after is not None else previous['baseline_after'] if previous else 0
        baseline = json.loads(previous['baselines']) if previous and previous['roster'] == roster else {}
        if previous:
            announced = identities(json.loads(previous['announced']))
        else:
            # Earlier notifications only carried episode numbers. Their work's
            # tracked season supplies the identity, even if a disk is still catching up.
            seasons = {row[0] for row in db.execute(
                "SELECT DISTINCT json_extract(payload,'$.season') FROM followups WHERE service=? AND work_key=?",
                (service, key))}
            historical = db.execute("""SELECT b.episodes FROM update_batches b
                WHERE b.service=? AND b.work_key=? AND b.instalments='[]' AND EXISTS
                (SELECT 1 FROM update_batch_jobs m JOIN delivery_jobs d ON d.id=m.job_id WHERE m.batch_id=b.id
                 AND d.status IN ('sending','unknown','sent'))""", (service, key))
            announced = {(s, '集', number, '') for row in historical for number in json.loads(row[0]) for s in seasons}
        # Retain prior sent identities through subscription pauses or a drive change.
        updated = False
        for drive, observation in observations.items():
            token = [observation['target']['account_fingerprint'], observation['target']['account'],
                     observation['target']['path'], observation['folder_id']]
            if baseline.get(drive,{}).get('identity') != token:
                if observation['checked_at'] < cutoff:
                    continue
                baseline[drive] = {'identity': token, 'items': serial(observation['items']),
                                   'full': serial(observation.get('full', set()))}
                updated = True
        if baseline_after is not None or not previous or previous['roster'] != roster or updated:
            db.execute("""INSERT INTO registration_notice_progress(service,work_key,roster,baselines,announced,baseline_after)
                          VALUES (?,?,?,?,?,?) ON CONFLICT(service,work_key) DO UPDATE SET
                          roster=excluded.roster, baselines=excluded.baselines, baseline_after=excluded.baseline_after""",
                       (service, key, roster, json.dumps(baseline, sort_keys=True), json.dumps(serial(announced)), cutoff))
        if not drives or set(drives) != set(observations) or set(drives) != set(baseline):
            return set()
        previous_observations = [{'items': identities(b['items']), 'full': identities(b.get('full', []))}
                                 for b in baseline.values()]
        announced_observation = {'items': announced,
            'full': identities(json.loads(previous['announced_full'])) if previous else set()}
        return {item for item in common_items(observations.values()) if not covered_item(item, announced_observation)
                and not all(covered_item(item, b) for b in previous_observations)}

    def _candidates(self, db, service, key, drives, observations):
        new = self._baseline(db, service, key, drives, observations)
        waiting = rechecks.wanted(db, service, key)
        if not waiting or not drives or set(drives) != set(observations):
            return new, {}
        full = identities(json.loads(db.execute(
            'SELECT announced_full FROM registration_notice_progress WHERE service=? AND work_key=?',
            (service, key)).fetchone()[0]))
        return new, {g: {item for item in items if all(
            item in obs['full'] if item in full else covered_item(item, obs) for obs in observations.values())}
            for g, items in waiting.items()}

    def process(self, service, work_key):
        n = self.notices
        rows = self.rows(work_key)
        observations, checks = self.read(service, rows, with_checks=True)
        drives, observed = self.targets(rows, observations)
        with closing(n.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            current = db.execute('SELECT * FROM update_subscriptions WHERE service=? AND work_key=? AND enabled=1',
                                 (service, work_key)).fetchone()
            if not rows or not current or version(rows) != version(self.rows(work_key, db)):
                return 0
            scope = rechecks.registration_scope(db, service, work_key, rows)
            rechecks.invalidate_scope(db, service, work_key, scope, current)
            fresh, waiting = self._candidates(db, service, work_key, drives, observed)
            candidates = fresh.union(*waiting.values())
            if not candidates:
                baselines = db.execute('SELECT baselines FROM registration_notice_progress WHERE service=? AND work_key=?',
                                       (service, work_key)).fetchone()
                status, message = self._waiting_status(drives, observed, checks, json.loads(baselines['baselines']))
                db.execute("""UPDATE update_subscriptions SET status=?, message=? WHERE service=? AND work_key=?""",
                           (status, message, service, work_key))
                return 0

        sub = n.subscription(current)
        full = candidates.intersection(*(obs['full'] for obs in observed.values()))
        sub['registration_targets'] = {drive: {
            **{k:v for k,v in value.items() if k not in ('items', 'full', 'checked_at')},
            'required_full': serial(full)} for drive,value in observed.items()}
        proof = n.verified_links(work_key, serial(candidates), sub)
        proofs = [{k:v for k,v in row.items() if k in {'drive','account','path','state','url','reason','episodes','instalments'}}
                  for row in proof.get('drives', []) if isinstance(row, dict)]
        usable = {}
        for row in proofs:
            drive = row.get('drive')
            if drive not in observed or drive in usable or row.get('state') != 'verified' or not row.get('url'):
                continue
            if (row.get('account'),row.get('path')) == (observed[drive]['target']['account'], observed[drive]['target']['path']):
                usable[drive] = row
        good = (candidates.intersection(*(identities(v.get('instalments', [])) for v in usable.values()))
                if set(usable) == set(drives) else set())
        # Verify that edits/switches during the remote proof did not change the
        # authoritative destinations. The callbacks can take multiple seconds.
        _, refreshed = self.targets(rows, self.read(service, rows))
        if any(d not in refreshed or refreshed[d]['target'] != observed[d]['target'] or
               refreshed[d]['folder_id'] != observed[d]['folder_id'] for d in drives):
            return 0
        with closing(n.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            live = db.execute('SELECT version,enabled FROM update_subscriptions WHERE service=? AND work_key=?',
                              (service,work_key)).fetchone()
            if (not live or not live['enabled'] or live['version'] != current['version'] or n.service() != service
                    or version(rows) != version(self.rows(work_key,db))):
                return 0
            if rechecks.registration_scope(db, service, work_key, rows) != scope:
                return 0
            fresh, waiting = self._candidates(db, service, work_key, drives, refreshed)
            remaining = fresh.union(*waiting.values())
            if not (remaining & candidates):
                return 0
            good &= remaining
            full &= set.intersection(*(obs['full'] for obs in refreshed.values())) & good
            if not good:
                reason = '；'.join(str(p.get('reason','')) for p in proofs if p.get('reason'))
                db.execute("""UPDATE update_subscriptions SET status='waiting_verification',message=?,proofs=?
                              WHERE service=? AND work_key=?""",
                           (reason[:1000] or '等待所有启用网盘的文件和自有分享通过验证', json.dumps(proofs), service,work_key))
                return 0
            groups = [dict(r) for r in db.execute("SELECT * FROM groups WHERE enabled=1 AND channel IN ('qq','xiaohongshu')")
                      if r['id'] in sub['group_ids']]
            if not groups:
                db.execute("UPDATE update_subscriptions SET status='needs_review',message='目标群已停用或删除，请重新选择' WHERE service=? AND work_key=?", (service,work_key))
                return 0
            title = rows[0]['title']
            if n.title_resolver:
                try:
                    title = n.title_resolver(service, work_key, title, list(usable.values()), db)
                except ValueError as error:
                    db.execute("UPDATE update_subscriptions SET status='needs_review',message=? WHERE service=? AND work_key=?",
                               (str(error)[:1000], service, work_key))
                    return 0
            recipients = defaultdict(list)
            for group in groups:
                items = good & (fresh | waiting.get(group['id'], set()))
                whole = items & full
                items = {i for i in items if not i[3] or (*i[:3], '') not in whole}
                if items:
                    recipients[frozenset(items)].append(group)
            if not recipients:
                return 0
            count = 0
            for items, targets in recipients.items():
                text = notice_text(title, items, [usable[d] for d in drives], full)
                encoded = json.dumps(serial(items))
                episodes = sorted({num for _,unit,num,_ in items if unit == '集'})
                batch = db.execute("""INSERT INTO update_batches
                    (service,work_key,title,episodes,status,text,instalments,registration_scope,full_instalments)
                    VALUES (?,?,?,?,'queued',?,?,?,?)""",
                    (service,work_key,title,json.dumps(episodes),text,encoded,scope,json.dumps(serial(items & full)))).lastrowid
                jobs = n.deliveries.enqueue(targets, {'title':title,'text':text}, f'update:{batch}',
                                            subscription_version=str(live['version']), db=db)
                db.executemany('INSERT INTO update_batch_jobs(batch_id,job_id) VALUES (?,?)',
                               ((batch,j['id']) for j in jobs))
                for job in jobs:
                    rechecks.forget(db, service, work_key, job['group_id'], items)
                count += len(jobs)
            prev = db.execute('SELECT announced,announced_full FROM registration_notice_progress WHERE service=? AND work_key=?',
                              (service,work_key)).fetchone()
            enqueued = set().union(*recipients)
            announced = identities(json.loads(prev['announced'])) | enqueued
            confirmed_full = identities(json.loads(prev['announced_full'])) | (full & enqueued)
            db.execute('UPDATE registration_notice_progress SET announced=?,announced_full=? WHERE service=? AND work_key=?',
                       (json.dumps(serial(announced)),json.dumps(serial(confirmed_full)),service,work_key))
            db.execute("UPDATE update_subscriptions SET status='active',message=?,proofs=? WHERE service=? AND work_key=?",
                       (f'已核实新增内容，为 {count} 个群生成通知', json.dumps(proofs),service,work_key))
            return count
