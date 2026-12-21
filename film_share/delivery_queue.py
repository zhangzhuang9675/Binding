"""Persistent per-target delivery queue.

The queue records intent and outcomes. A platform-specific Windows executor is
responsible for claiming a job and reporting its result later.
"""
import hashlib
import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path



ORPHAN_INTERRUPTED_ERROR = "上次领取任务后执行端中断，未收到可核实的结果；请核对群消息，不会自动重发"


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class DeliveryQueue:
    def __init__(self, path):
        self.path = str(path)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._closed = False
        self.db = sqlite3.connect(path, timeout=10, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS delivery_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fingerprint TEXT NOT NULL UNIQUE,
                group_id INTEGER NOT NULL,
                target_channel TEXT NOT NULL,
                target_name TEXT NOT NULL,
                target_identifier TEXT NOT NULL,
                target_subchannel TEXT NOT NULL DEFAULT '',
                subscription_version TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL,
                text TEXT NOT NULL,
                poster_path TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                attempts INTEGER NOT NULL DEFAULT 0,
                last_error TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS delivery_jobs_status ON delivery_jobs(status, id);
            CREATE INDEX IF NOT EXISTS delivery_jobs_group ON delivery_jobs(group_id, id);
            CREATE INDEX IF NOT EXISTS delivery_jobs_updated ON delivery_jobs(updated_at, id);
            CREATE INDEX IF NOT EXISTS delivery_jobs_target_status ON delivery_jobs(target_channel, status, id);
        """)
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(delivery_jobs)")}
        if 'subscription_version' not in columns:
            self.db.execute("ALTER TABLE delivery_jobs ADD COLUMN subscription_version TEXT NOT NULL DEFAULT ''")

    @staticmethod
    def _fingerprint(group, message, operation_id="", subscription_version=""):
        value = {"group_id": group["id"], "channel": group["channel"],
                 "identifier": group["identifier"], "subchannel": group.get("subchannel", ""),
                 "title": message["title"], "text": message["text"],
                 "poster_path": message.get("poster_path", "") or "",
                 "operation_id": operation_id, "subscription_version": subscription_version}
        raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    @staticmethod
    def _message(message):
        if not isinstance(message, dict) or not isinstance(message.get("title"), str) or not message["title"].strip() or not isinstance(message.get("text"), str) or not message["text"].strip():
            raise ValueError("消息标题和正文不能为空")
        poster = message.get("poster_path", "")
        if poster is not None and (not isinstance(poster, str) or len(poster) > 4000):
            raise ValueError("海报路径格式不正确")
        return {"title": message["title"].strip(), "text": message["text"].strip(), "poster_path": poster or ""}

    def enqueue(self, groups, message, operation_id="", *, subscription_version="", db=None):
        if not isinstance(operation_id, str) or len(operation_id) > 100:
            raise ValueError("入队操作标识格式不正确")
        if not isinstance(subscription_version, str) or len(subscription_version) > 200:
            raise ValueError("订阅版本格式不正确")
        message = self._message(message)
        if not isinstance(groups, list):
            raise ValueError("目标列表格式不正确")
        created = []
        now = _now()
        with self._write(db) as connection:
            for group in groups:
                if not isinstance(group, dict) or not group.get("enabled"):
                    continue
                required = ("id", "channel", "name")
                if any(key not in group for key in required):
                    raise ValueError("目标配置不完整")
                if (not isinstance(group["name"], str) or not group["name"].strip()
                        or not isinstance(group["channel"], str)):
                    raise ValueError("目标配置不完整")
                raw_identifier = group.get("identifier", "")
                if group["channel"] == "xiaohongshu":
                    # 小红书按群名称定位。数据库中的 identifier 只为旧
                    # 版本和旧队列保留，新的队列快照统一使用群名称。
                    target_identifier = group["name"].strip()
                elif isinstance(raw_identifier, str) and raw_identifier.strip():
                    target_identifier = raw_identifier.strip()
                else:
                    raise ValueError("目标配置不完整")
                subchannel = group.get("subchannel", "") or ""
                if group["channel"] == "qq_channel" and (not isinstance(subchannel, str) or not subchannel.strip()):
                    raise ValueError("QQ 频道目标必须填写子频道")
                if not isinstance(subchannel, str):
                    raise ValueError("目标子频道格式不正确")
                normalized_group = {**group, "identifier": target_identifier}
                fingerprint = self._fingerprint(normalized_group, message, operation_id, subscription_version)
                legacy_fingerprint = None
                if (group["channel"] == "xiaohongshu" and isinstance(raw_identifier, str)
                        and raw_identifier.strip() and raw_identifier.strip() != target_identifier):
                    legacy_fingerprint = self._fingerprint(
                        {**group, "identifier": raw_identifier.strip()}, message, operation_id, subscription_version)
                fingerprints = [fingerprint] + ([legacy_fingerprint] if legacy_fingerprint else [])
                placeholders = ",".join("?" for _ in fingerprints)
                existing = connection.execute(
                    f"SELECT * FROM delivery_jobs WHERE fingerprint IN ({placeholders}) ORDER BY id LIMIT 1",
                    fingerprints,
                ).fetchone()
                if existing:
                    created.append(dict(existing))
                    continue
                connection.execute("""INSERT OR IGNORE INTO delivery_jobs
                    (fingerprint,group_id,target_channel,target_name,target_identifier,target_subchannel,subscription_version,title,text,poster_path,created_at,updated_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""", (fingerprint, group["id"], group["channel"], group["name"].strip(), target_identifier, subchannel.strip(), subscription_version, message["title"], message["text"], message["poster_path"], now, now))
                row = connection.execute("SELECT * FROM delivery_jobs WHERE fingerprint=?", (fingerprint,)).fetchone()
                created.append(dict(row))
        return created

    def list(self, statuses=None):
        query, args = "SELECT * FROM delivery_jobs", []
        if statuses:
            values = tuple(statuses)
            query += " WHERE status IN (%s)" % ",".join("?" for _ in values)
            args.extend(values)
        query += " ORDER BY id DESC"
        with self._lock:
            self._ensure_open()
            # Keep the queue's historical low-level shape stable. WebApp
            # attaches the operator state contract at the API projection
            # boundary, while workers and existing callers receive rows that
            # only contain persisted queue columns.
            return [dict(row) for row in self.db.execute(query, args)]

    def list_page(self, *, page=1, page_size=50, statuses=None, status='', channel='', query='', query_text=None, job_id=None):
        if type(page) is not int or page < 1 or type(page_size) is not int or not 1 <= page_size <= 200:
            raise ValueError('队列分页参数不正确')
        if statuses is not None:
            statuses = tuple(statuses)
        elif status:
            statuses = (status,)
        allowed_statuses = {'pending', 'sending', 'sent', 'failed', 'unknown', 'cancelled'}
        if statuses is not None and (not statuses or any(value not in allowed_statuses for value in statuses)):
            raise ValueError('队列状态筛选不正确')
        if channel and channel not in {'qq', 'qq_channel', 'xiaohongshu'}:
            raise ValueError('队列渠道筛选不正确')
        if query_text is not None:
            query = query_text
        if not isinstance(query, str) or len(query) > 200:
            raise ValueError('队列搜索条件不正确')
        clauses, args = [], []
        if job_id is not None:
            if type(job_id) is not int or not 1 <= job_id <= 2**63 - 1:
                raise ValueError('队列任务标识不正确')
            clauses.append('id=?')
            args.append(job_id)
        if channel:
            clauses.append('target_channel=?')
            args.append(channel)
        if query.strip():
            term = f'%{query.strip()}%'
            clauses.append('(title LIKE ? OR text LIKE ? OR target_name LIKE ? OR last_error LIKE ?)')
            args.extend([term] * 4)
        where = (' WHERE ' + ' AND '.join(clauses)) if clauses else ''
        with self._lock, self.db:
            self._ensure_open()
            self.db.execute('BEGIN')
            counts = {row['status']: row['count'] for row in self.db.execute(
                'SELECT status,COUNT(*) AS count FROM delivery_jobs' + where + ' GROUP BY status', args)}
            total = sum(counts.values())
            if statuses:
                total = sum(counts.get(value, 0) for value in set(statuses))
                clauses.append('status IN (%s)' % ','.join('?' for _ in statuses))
                args.extend(statuses)
                where = ' WHERE ' + ' AND '.join(clauses)
            offset = min((page - 1) * page_size, total)
            rows = self.db.execute('SELECT * FROM delivery_jobs' + where + ' ORDER BY id DESC LIMIT ? OFFSET ?',
                                    [*args, page_size, offset]).fetchall()
            return {'items': [dict(row) for row in rows], 'total': total, 'page': page,
                    'page_size': page_size, 'counts': counts}

    @contextmanager
    def _write(self, db=None):
        if db is not None:
            # AgentHealth already holds the database write transaction. Taking
            # the local queue lock here could invert lock order with callers
            # that hold it while waiting for SQLite's write lock.
            self._ensure_open()
            if not db.in_transaction:
                raise ValueError('外部队列操作必须持有事务')
            yield db
        else:
            with self._lock, self.db:
                self._ensure_open()
                self.db.execute('BEGIN IMMEDIATE')
                yield self.db

    def claim(self, job_id, *, db=None, can_claim=None):
        if type(job_id) is not int:
            raise ValueError("队列任务标识不正确")
        now = _now()
        with self._write(db) as connection:
            row = connection.execute("SELECT * FROM delivery_jobs WHERE id=?", (job_id,)).fetchone()
            if row and row['status'] == 'pending' and not self._target_current(connection, row):
                connection.execute("UPDATE delivery_jobs SET status='cancelled',last_error='目标群已停用、删除或修改' WHERE id=?", (job_id,))
                return None
            if row and row['status'] == 'pending' and can_claim and not can_claim(connection, row):
                return None
            if row and row['status'] == 'failed':
                raise ValueError("发送失败任务请先显式重试")
            updated = connection.execute("UPDATE delivery_jobs SET status='sending', attempts=attempts+1, last_error='', updated_at=? WHERE id=? AND status='pending'", (now, job_id)).rowcount
            if updated != 1:
                raise ValueError("任务当前不能发送，请先核对状态")
            row = connection.execute("SELECT * FROM delivery_jobs WHERE id=?", (job_id,)).fetchone()
            return dict(row)

    def claim_next(self, *, db=None, can_claim=None):
        now = _now()
        with self._write(db) as connection:
            rows = list(connection.execute("SELECT * FROM delivery_jobs WHERE status='pending' ORDER BY id"))
            for row in rows:
                job_id = row['id']
                if not self._target_current(connection, row):
                    connection.execute("UPDATE delivery_jobs SET status='cancelled',last_error='目标群已停用、删除或修改',updated_at=? WHERE id=? AND status='pending'", (now, job_id))
                    continue
                if can_claim and not can_claim(connection, row):
                    continue
                changed = connection.execute("UPDATE delivery_jobs SET status='sending',attempts=attempts+1,last_error='',updated_at=? WHERE id=? AND status='pending'", (now, job_id)).rowcount
                if changed == 1:
                    return dict(connection.execute("SELECT * FROM delivery_jobs WHERE id=?", (job_id,)).fetchone())
            return None

    @staticmethod
    def _target_current(connection, job):
        # Standalone queues and old CLI fixtures have no groups table. The web
        # application always has it and rechecks the live opt-in at claim time.
        if not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='groups'").fetchone():
            return True
        group = connection.execute('SELECT * FROM groups WHERE id=?', (job['group_id'],)).fetchone()
        if not group or not group['enabled'] or group['channel'] != job['target_channel']:
            return False
        # 小红书目标按群名称定位。旧队列中的 target_identifier 可能仍是
        # 历史完整标识，不能因为这个已废弃字段变化而取消发送任务。
        same_target = group['name'] == job['target_name'] if job['target_channel'] == 'xiaohongshu' else (
            group['identifier'] == job['target_identifier'] and group['name'] == job['target_name'])
        return bool(same_target and (group['subchannel'] or '') == job['target_subchannel'])

    def recover_orphans(self, *, db=None):
        """Make unreported claims inspectable without ever re-dispatching them.

        The single desktop worker calls this only while owning its process lock,
        after flushing all durable local outcomes and before claiming new work.
        A lost claim response or interruption before the local journal starts
        must become unknown, because a desktop gesture cannot be ruled out.
        """
        with self._write(db) as connection:
            rows = connection.execute("SELECT * FROM delivery_jobs WHERE status='sending' ORDER BY id").fetchall()
            if not rows:
                return []
            updated_at = _now()
            connection.execute("UPDATE delivery_jobs SET status='unknown',last_error=?,updated_at=? WHERE status='sending'", (ORPHAN_INTERRUPTED_ERROR, updated_at))
            return [dict(row, status="unknown", last_error=ORPHAN_INTERRUPTED_ERROR, updated_at=updated_at) for row in rows]

    def finish(self, job_id, status, error="", *, db=None):
        if type(job_id) is not int or job_id < 1 or status not in ("sent", "failed", "unknown") or not isinstance(error, str) or len(error) > 2000:
            raise ValueError("发送结果格式不正确")
        with self._write(db) as connection:
            updated = connection.execute("UPDATE delivery_jobs SET status=?, last_error=?, updated_at=? WHERE id=? AND status='sending'", (status, error, _now(), job_id)).rowcount
            if updated != 1:
                row = connection.execute("SELECT * FROM delivery_jobs WHERE id=?", (job_id,)).fetchone()
                if row and row["status"] == status and row["last_error"] == error:
                    return dict(row)
                raise ValueError("任务不在发送中")
            row = connection.execute("SELECT * FROM delivery_jobs WHERE id=?", (job_id,)).fetchone()
            return dict(row)

    def retry_failed(self, job_id, *, db=None, can_retry=None):
        """Explicitly make one known pre-send failure claimable again."""
        if type(job_id) is not int or job_id < 1:
            raise ValueError("队列任务标识不正确")
        with self._write(db) as connection:
            row = connection.execute("SELECT * FROM delivery_jobs WHERE id=?", (job_id,)).fetchone()
            if not row:
                raise ValueError("发送任务不存在")
            if row['status'] != 'failed':
                raise ValueError("只有发送失败的任务可以重试")
            if not self._target_current(connection, row):
                connection.execute("UPDATE delivery_jobs SET status='cancelled',last_error=?,updated_at=? WHERE id=?",
                                   ('目标群已停用、删除或修改', _now(), job_id))
                return dict(connection.execute("SELECT * FROM delivery_jobs WHERE id=?", (job_id,)).fetchone())
            if can_retry and not can_retry(connection, row):
                return dict(connection.execute("SELECT * FROM delivery_jobs WHERE id=?", (job_id,)).fetchone())
            updated = connection.execute(
                "UPDATE delivery_jobs SET status='pending',last_error='',updated_at=? WHERE id=? AND status='failed'",
                (_now(), job_id)).rowcount
            if updated != 1:
                row = connection.execute("SELECT status FROM delivery_jobs WHERE id=?", (job_id,)).fetchone()
                if not row:
                    raise ValueError("发送任务不存在")
                raise ValueError("只有发送失败的任务可以重试")
            return dict(connection.execute("SELECT * FROM delivery_jobs WHERE id=?", (job_id,)).fetchone())

    def reconcile_unknown(self, job_id, status, *, db=None):
        """Resolve one uncertain result after the operator checked the target."""
        if type(job_id) is not int or job_id < 1 or status not in ('sent', 'failed'):
            raise ValueError("核对结果格式不正确")
        error = '' if status == 'sent' else '人工核对确认未发送，可手动重试'
        with self._write(db) as connection:
            updated = connection.execute(
                "UPDATE delivery_jobs SET status=?,last_error=?,updated_at=? WHERE id=? AND status='unknown'",
                (status, error, _now(), job_id)).rowcount
            if updated != 1:
                row = connection.execute("SELECT status FROM delivery_jobs WHERE id=?", (job_id,)).fetchone()
                if not row:
                    raise ValueError("发送任务不存在")
                raise ValueError("只有结果待核对的任务可以人工核对")
            return dict(connection.execute("SELECT * FROM delivery_jobs WHERE id=?", (job_id,)).fetchone())

    def get(self, job_id):
        with self._lock:
            self._ensure_open()
            row = self.db.execute("SELECT * FROM delivery_jobs WHERE id=?", (job_id,)).fetchone()
            if not row:
                raise ValueError("发送任务不存在")
            return dict(row)

    def confirm_sent(self, job_id):
        """Reconcile an unknown result after a separate read-only GUI check."""
        if type(job_id) is not int or job_id < 1:
            raise ValueError("队列任务标识不正确")
        with self._lock, self.db:
            self._ensure_open()
            changed = self.db.execute("UPDATE delivery_jobs SET status='sent',last_error='',updated_at=? WHERE id=? AND status='unknown'", (_now(),job_id)).rowcount
            if changed != 1:
                raise ValueError("只有待核对任务可以通过只读核验确认为已发送")
            return dict(self.db.execute("SELECT * FROM delivery_jobs WHERE id=?", (job_id,)).fetchone())

    def _ensure_open(self):
        if self._closed:
            raise RuntimeError("发送队列已关闭")

    def close(self):
        with self._lock:
            if not self._closed:
                self.db.close()
                self._closed = True
