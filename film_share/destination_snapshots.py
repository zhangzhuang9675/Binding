"""Append-only destination directory snapshots and safe delta comparison."""
import hashlib
import json
from datetime import datetime, timezone

from .web_store import WebStore


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def _canonical(entries):
    result = []
    for entry in entries if isinstance(entries, (list, tuple)) else ():
        if not isinstance(entry, dict) or not isinstance(entry.get('path'), str):
            continue
        result.append({
            'path': entry['path'][:1000], 'fid': str(entry.get('fid', ''))[:200],
            'name': str(entry.get('name', ''))[:500], 'size': int(entry.get('size', 0) or 0),
            'episode': entry.get('episode') if isinstance(entry.get('episode'), int) else None,
            'season': entry.get('season') if isinstance(entry.get('season'), int) else None,
        })
    return sorted(result, key=lambda item: (item['path'], item['fid']))


class DestinationSnapshotStore:
    def __init__(self, path):
        self.path = path
        with WebStore(path):
            pass

    @staticmethod
    def _row(row):
        if row is None:
            return None
        result = dict(row)
        result['complete'] = bool(result['complete'])
        result['episode_numbers'] = json.loads(result.get('episode_numbers') or '[]')
        result['entries'] = json.loads(result.get('entries_json') or '[]')
        result['visible_entry_count'] = len(result['entries'])
        result['entries_truncated'] = int(result.get('entry_count') or 0) > result['visible_entry_count']
        result.pop('account_fingerprint', None)
        return result

    def capture(self, *, service, work_key='', followup_id=None, drive='', account='',
                account_fingerprint='', directory_id='', normalized_path='', task_key='',
                entries=None, complete=False, latest_season=None, latest_episode=None,
                episode_numbers=None, reason='', run_id=None):
        canonical_entries = _canonical(entries or [])
        payload = json.dumps(canonical_entries, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        content_hash = hashlib.sha256(payload.encode('utf-8')).hexdigest()
        stamp = _now()
        visible_entries = canonical_entries[:500]
        total_size = sum(item['size'] for item in canonical_entries)
        with WebStore(self.path) as store, store.db:
            existing = store.db.execute('''SELECT * FROM destination_snapshots WHERE
                service=? AND work_key=? AND drive=? AND account=? AND account_fingerprint=?
                AND normalized_path=? AND content_hash=?''',
                (service, work_key, drive, account, account_fingerprint, normalized_path, content_hash)).fetchone()
            if existing is not None and bool(complete) and not bool(existing['complete']):
                store.db.execute('''UPDATE destination_snapshots SET complete=1,reason=?,run_id=?,
                    observed_at=?,latest_season=?,latest_episode=?,episode_numbers=?,entries_json=? WHERE id=?''',
                    (str(reason or '')[:1000], run_id, stamp, latest_season, latest_episode,
                     json.dumps(sorted(set(episode_numbers or [])), ensure_ascii=False),
                     json.dumps(visible_entries, ensure_ascii=False), existing['id']))
            cursor = store.db.execute('''INSERT OR IGNORE INTO destination_snapshots(
                service,work_key,followup_id,drive,account,account_fingerprint,directory_id,normalized_path,
                task_key,content_hash,complete,entry_count,total_size,latest_season,latest_episode,
                episode_numbers,entries_json,reason,run_id,observed_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (service, work_key, followup_id, drive, account, account_fingerprint, directory_id,
                 normalized_path, task_key, content_hash, int(bool(complete)), len(canonical_entries),
                 total_size, latest_season, latest_episode, json.dumps(sorted(set(episode_numbers or [])),
                 ensure_ascii=False), json.dumps(visible_entries, ensure_ascii=False), str(reason or '')[:1000], run_id, stamp))
            snapshot_id = cursor.lastrowid
            if not snapshot_id:
                snapshot_id = store.db.execute('''SELECT id FROM destination_snapshots WHERE
                    service=? AND work_key=? AND drive=? AND account=? AND account_fingerprint=?
                    AND normalized_path=? AND content_hash=?''',
                    (service, work_key, drive, account, account_fingerprint, normalized_path, content_hash)).fetchone()[0]
            for entry in canonical_entries:
                store.db.execute('''INSERT OR IGNORE INTO destination_snapshot_entries(
                    snapshot_id,relative_path,file_id,name,size,episode,season) VALUES (?,?,?,?,?,?,?)''',
                    (snapshot_id, entry['path'], entry['fid'], entry['name'], entry['size'],
                     entry['episode'], entry['season']))
            row = store.db.execute('SELECT * FROM destination_snapshots WHERE id=?', (snapshot_id,)).fetchone()
        return self._row(row)

    @staticmethod
    def compare(previous, current):
        if not previous or not current or not current.get('complete'):
            return {'complete': False, 'added': [], 'changed': [], 'episodes': []}
        old = {item['path']: item for item in previous.get('entries', [])}
        new = {item['path']: item for item in current.get('entries', [])}
        added = [item for path, item in new.items() if path not in old]
        changed = [item for path, item in new.items() if path in old and (item.get('fid') != old[path].get('fid') or item.get('size') != old[path].get('size'))]
        episodes = sorted({item['episode'] for item in added + changed if isinstance(item.get('episode'), int)})
        return {'complete': True, 'added': added[:500], 'changed': changed[:500], 'episodes': episodes}

    def latest(self, work_key, drive, account, *, service=None, path=None, complete=True):
        with WebStore(self.path) as store:
            args = [work_key, drive, account]
            query = 'SELECT * FROM destination_snapshots WHERE work_key=? AND drive=? AND account=?'
            if service is not None:
                query += ' AND service=?'
                args.append(service)
            if path is not None:
                query += ' AND normalized_path=?'
                args.append(path)
            if complete:
                query += ' AND complete=1'
            query += ' ORDER BY observed_at DESC,id DESC LIMIT 1'
            return self._row(store.db.execute(query, args).fetchone())

    def history(self, work_key, *, service=None, limit=100):
        with WebStore(self.path) as store:
            args = [work_key]
            query = 'SELECT * FROM destination_snapshots WHERE work_key=?'
            if service is not None:
                query += ' AND service=?'
                args.append(service)
            query += ' ORDER BY observed_at DESC,id DESC LIMIT ?'
            args.append(limit)
            return [self._row(row) for row in store.db.execute(query, args)]
