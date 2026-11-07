"""Persistent per-target delivery queue.

The queue records intent and outcomes. A platform-specific Windows executor is
responsible for claiming a job and reporting its result later.
"""
import hashlib
import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path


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
        """)

    @staticmethod
    def _fingerprint(group, message, operation_id=""):
        value = {"group_id": group["id"], "channel": group["channel"],
                 "identifier": group["identifier"], "subchannel": group.get("subchannel", ""),
                 "title": message["title"], "text": message["text"],
                 "poster_path": message.get("poster_path", "") or "",
                 "operation_id": operation_id}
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

    def enqueue(self, groups, message, operation_id=""):
        if not isinstance(operation_id, str) or len(operation_id) > 100:
            raise ValueError("入队操作标识格式不正确")
        message = self._message(message)
        if not isinstance(groups, list):
            raise ValueError("目标列表格式不正确")
        created = []
        now = _now()
        with self._lock, self.db:
            self._ensure_open()
            for group in groups:
                if not isinstance(group, dict) or not group.get("enabled"):
                    continue
                required = ("id", "channel", "name", "identifier")
                if any(key not in group for key in required):
                    raise ValueError("目标配置不完整")
                subchannel = group.get("subchannel", "") or ""
                if group["channel"] == "qq_channel" and (not isinstance(subchannel, str) or not subchannel.strip()):
                    raise ValueError("QQ 频道目标必须填写子频道")
                if not isinstance(subchannel, str):
                    raise ValueError("目标子频道格式不正确")
                fingerprint = self._fingerprint(group, message, operation_id)
                self.db.execute("""INSERT OR IGNORE INTO delivery_jobs
                    (fingerprint,group_id,target_channel,target_name,target_identifier,target_subchannel,title,text,poster_path,created_at,updated_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?)""", (fingerprint, group["id"], group["channel"], group["name"].strip(), group["identifier"].strip(), subchannel.strip(), message["title"], message["text"], message["poster_path"], now, now))
                row = self.db.execute("SELECT * FROM delivery_jobs WHERE fingerprint=?", (fingerprint,)).fetchone()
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
            return [dict(row) for row in self.db.execute(query, args)]

    def claim(self, job_id):
        if type(job_id) is not int:
            raise ValueError("队列任务标识不正确")
        now = _now()
        with self._lock, self.db:
            self._ensure_open()
            updated = self.db.execute("UPDATE delivery_jobs SET status='sending', attempts=attempts+1, last_error='', updated_at=? WHERE id=? AND status IN ('pending','failed')", (now, job_id)).rowcount
            if updated != 1:
                raise ValueError("任务当前不能发送，请先核对状态")
            row = self.db.execute("SELECT * FROM delivery_jobs WHERE id=?", (job_id,)).fetchone()
            return dict(row)

    def claim_next(self):
        now = _now()
        with self._lock, self.db:
            self._ensure_open()
            row = self.db.execute("SELECT id FROM delivery_jobs WHERE status='pending' ORDER BY id LIMIT 1").fetchone()
            if not row:
                return None
            job_id = row["id"]
            changed = self.db.execute("UPDATE delivery_jobs SET status='sending',attempts=attempts+1,last_error='',updated_at=? WHERE id=? AND status='pending'", (now, job_id)).rowcount
            if changed != 1:
                return None
            return dict(self.db.execute("SELECT * FROM delivery_jobs WHERE id=?", (job_id,)).fetchone())

    def finish(self, job_id, status, error=""):
        if status not in ("sent", "failed", "unknown") or not isinstance(error, str) or len(error) > 2000:
            raise ValueError("发送结果格式不正确")
        with self._lock, self.db:
            self._ensure_open()
            updated = self.db.execute("UPDATE delivery_jobs SET status=?, last_error=?, updated_at=? WHERE id=? AND status='sending'", (status, error, _now(), job_id)).rowcount
            if updated != 1:
                raise ValueError("任务不在发送中")
            row = self.db.execute("SELECT * FROM delivery_jobs WHERE id=?", (job_id,)).fetchone()
            return dict(row)

    def get(self, job_id):
        with self._lock:
            self._ensure_open()
            row = self.db.execute("SELECT * FROM delivery_jobs WHERE id=?", (job_id,)).fetchone()
            if not row:
                raise ValueError("发送任务不存在")
            return dict(row)

    def _ensure_open(self):
        if self._closed:
            raise RuntimeError("发送队列已关闭")

    def close(self):
        with self._lock:
            if not self._closed:
                self.db.close()
                self._closed = True
