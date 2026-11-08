"""A single persisted desktop sender lease, independent of pairing credentials."""
import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone


class AgentBusy(ValueError):
    """Another live worker owns the queue; never recover its active gesture."""


class AgentHealth:
    TTL = 120

    def __init__(self, path):
        self.path = str(path)
        with closing(self.connect()) as db, db:
            db.execute('''CREATE TABLE IF NOT EXISTS sender_lease (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                instance_id TEXT NOT NULL, last_seen REAL NOT NULL,
                state TEXT NOT NULL, job_id INTEGER)''')

    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    @staticmethod
    def validate_owner(owner):
        if not isinstance(owner, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', owner):
            raise ValueError('执行端实例标识不正确')

    def heartbeat(self, payload):
        if not isinstance(payload, dict) or set(payload) - {'instance_id', 'state', 'job_id'}:
            raise ValueError('执行端心跳格式不正确')
        owner, state, job_id = (payload.get(key) for key in ('instance_id', 'state', 'job_id'))
        self.validate_owner(owner)
        if state not in ('idle', 'sending', 'error', 'stopped') or (job_id is not None and (type(job_id) is not int or job_id < 1)):
            raise ValueError('执行端心跳状态不正确')
        now = time.time()
        with closing(self.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM sender_lease WHERE singleton=1').fetchone()
            if state == 'stopped':
                if row and row['instance_id'] == owner:
                    db.execute('DELETE FROM sender_lease WHERE singleton=1')
                return {'ok': True}
            if row and row['last_seen'] > now - self.TTL and row['instance_id'] != owner:
                raise AgentBusy('另一执行端仍在线，请先停止原执行端，或等待心跳过期后重试')
            db.execute('''INSERT INTO sender_lease VALUES (1,?,?,?,?)
                ON CONFLICT(singleton) DO UPDATE SET instance_id=excluded.instance_id,
                last_seen=excluded.last_seen,state=excluded.state,job_id=excluded.job_id''',
                       (owner, now, state, job_id))
        return {'ok': True}

    def _assert_owner(self, db, owner):
        if owner:
            self.validate_owner(owner)
        row = db.execute('SELECT * FROM sender_lease WHERE singleton=1').fetchone()
        if row is None:
            if owner:
                raise AgentBusy('执行端尚未取得发送会话，请先发送心跳')
            # Keep legacy clients usable only before any lease is acquired.
            return
        if row['last_seen'] <= time.time() - self.TTL:
            raise AgentBusy('执行端发送会话已过期，请重新发送心跳后重试')
        if row['instance_id'] != owner:
            raise AgentBusy('另一执行端仍在线，不能领取、修改或恢复它的任务')

    def assert_owner(self, owner=''):
        with closing(self.connect()) as db:
            self._assert_owner(db, owner)

    def perform(self, owner, operation):
        """Authorize and mutate the queue under one SQLite write transaction.

        ``operation`` must use the supplied connection and must not commit it.
        Heartbeats use the same database lock, so lease takeover cannot race a
        successful authorization and the associated queue mutation.
        """
        with closing(self.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            self._assert_owner(db, owner)
            return operation(db)

    def state(self):
        with closing(self.connect()) as db:
            row = db.execute('SELECT * FROM sender_lease WHERE singleton=1').fetchone()
        online = bool(row and row['last_seen'] > time.time() - self.TTL)
        return {'online': online, 'state': row['state'] if online else 'offline',
                'job_id': row['job_id'] if online else None,
                'last_seen_at': datetime.fromtimestamp(row['last_seen'], timezone.utc).isoformat(timespec='seconds') if row else None}
