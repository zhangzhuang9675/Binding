"""Serialize destination scans and remember submitted and confirmed instalments."""
import hashlib
import json
import os
import sqlite3
from collections import defaultdict
from contextlib import closing, contextmanager
from pathlib import Path

from .episodes import MAX_EPISODES
from .sender_transport import AgentInstanceLock, SenderInstanceBusy


class IncrementalRunUnavailable(ValueError):
    pass


def _key(instalment):
    season, unit, number, parts = instalment
    if (season is not None and (type(season) is not int or season < 1)
            or unit not in ('集', '期') or type(number) is not int or not 1 <= number <= MAX_EPISODES
            or not isinstance(parts, (list, tuple)) or any(p not in ('上', '中', '下') for p in parts)):
        raise IncrementalRunUnavailable('无法确认待转存文件的集期')
    mask = sum({'上': 1, '中': 2, '下': 4}[p] for p in set(parts))
    return (season or 0, unit, number, mask)


def _digest(values):
    return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()


def transfer_target(scope):
    return _digest([scope[k] for k in ('service', 'drive', 'account', 'path', 'account_fingerprint')]
                   + [scope['resource']['work_key']])


def confirm_visible_transfers(db, target, owned, *, full_editions=(), attempt_ids=None):
    """Confirm matching inventory inside the caller's transaction or destination lock."""
    if owned is None:
        raise IncrementalRunUnavailable('目标目录未核实')
    clause = 'target=? AND confirmed=0'
    params = (target,)
    if attempt_ids is not None:
        if not attempt_ids:
            return
        # A background scan must not acknowledge a later reservation of the same number.
        clause += ' AND attempt_id IN (SELECT value FROM json_each(?))'
        params += (json.dumps(attempt_ids),)
    pending = db.execute('SELECT season,unit,number,parts FROM registration_file_transfers WHERE ' + clause,
                         params).fetchall()
    if not pending and attempt_ids is not None:
        return
    inventory = defaultdict(int)
    proven_full = {_key(item)[:3] for item in full_editions}
    for item in owned:
        season, unit, number, mask = _key(item)
        # An unlabeled file can confirm that identity, but cannot prove a specific part.
        inventory[season, unit, number] |= mask or 8
    confirmed = []
    for season, unit, number, mask in pending:
        found = inventory.get((season, unit, number))
        if found is not None and ((not mask and found & 8)
                or (mask and (found & mask == mask or (season, unit, number) in proven_full))):
            confirmed.append((target, season, unit, number, mask))
    db.executemany('UPDATE registration_file_transfers SET confirmed=1 WHERE target=? AND season=? '
                   'AND unit=? AND number=? AND parts=? AND confirmed=0', confirmed)


class _TransferJournal:
    def __init__(self, db, target):
        self.db = db
        self.target = target
        self.checked = False

    def reconcile(self, owned, *, full_editions=()):
        with self.db:
            confirm_visible_transfers(self.db, self.target, owned, full_editions=full_editions)
        self.checked = True

    def _can_send(self, identity):
        if not self.checked:
            raise IncrementalRunUnavailable('请先核对目标目录')
        season, unit, number, mask = identity
        conflict = self.db.execute('''SELECT 1 FROM registration_file_transfers WHERE target=?
            AND (season=? OR season=0 OR ?=0) AND unit=? AND number=?
            AND (parts=0 OR ?=0 OR (parts & ?) != 0) LIMIT 1''',
            (self.target, season, season, unit, number, mask, mask)).fetchone()
        return conflict is None

    def eligible(self, files):
        return [item for item in files if self._can_send(_key(item['instalment']))]

    def reserve(self, files):
        """Commit before dispatch so interrupts, retries and sibling sources cannot re-send."""
        selected = []
        with self.db:
            for item in files:
                identity = _key(item['instalment'])
                if self._can_send(identity):
                    self.db.execute('INSERT INTO registration_file_transfers(target,season,unit,number,parts) '
                                    'VALUES(?,?,?,?,?)', (self.target, *identity))
                    selected.append(item)
        return selected

    def reject(self, files):
        """Release only a request known to have made no changes on the provider."""
        with self.db:
            self.db.executemany('DELETE FROM registration_file_transfers WHERE target=? AND season=? AND unit=? '
                                'AND number=? AND parts=? AND confirmed=0',
                                [(self.target, *_key(f['instalment'])) for f in files])


@contextmanager
def incremental_run(scope, *, db_path=None):
    path = Path(db_path or os.environ['BINDING_REGISTRATION_DB'])
    identity = [scope[k] for k in ('service', 'drive', 'account', 'path')]
    lock_path = path.parent / 'transfer-locks' / (_digest(identity) + '.lock')
    target = transfer_target(scope)
    try:
        with AgentInstanceLock(lock_path), closing(sqlite3.connect(path.resolve().as_uri() + '?mode=rw',
                                                                   uri=True, timeout=10)) as db:
            journal = _TransferJournal(db, target)
            try:
                yield journal
            finally:
                if journal.checked and scope['resource'].get('id'):
                    with db:
                        db.execute('UPDATE registration_owned_sync SET next_check=0 WHERE resource_id=? AND service=? AND drive=?',
                                   (scope['resource']['id'], scope['service'], scope['drive']))
    except SenderInstanceBusy:
        raise IncrementalRunUnavailable('该网盘目录正在核对或转存，请稍后再试') from None
