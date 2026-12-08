"""Loopback-only sender protocol and a durable, local outcome journal.

The journal stores only job IDs and outcomes, never credentials or message text.
Call ``begin`` before invoking a desktop driver and ``save`` after it returns.
Flush existing outcomes before claiming more work. A process interrupted between
those calls reports an unknown result on restart instead of sending it again.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


MAX_RESPONSE = 2 * 1024 * 1024
INTERRUPTED_ERROR = "执行端在完成发送确认前退出，请核对群消息；不会自动重发"


class SenderTransportError(RuntimeError):
    """Sanitized transport failure; safe to put in local logs."""


class SenderOutcomeConflict(SenderTransportError):
    """The server already resolved or reset this job's outcome."""


class SenderLeaseLost(SenderTransportError):
    """The server explicitly rejected this sender's credentials or ownership."""


class SenderTokenRejected(SenderLeaseLost):
    """The worker must reload its local pairing credentials."""


class OutcomeConflict(ValueError):
    """An outcome is already durable and must not be silently replaced."""


class SenderInstanceBusy(RuntimeError):
    """Another sender process already owns the desktop session."""


class AgentInstanceLock:
    """Cross-platform non-blocking lock for the one desktop sender process.

    The lock file is deliberately retained after release.  Deleting it would
    introduce a race where a second process creates a new inode between the
    first process' existence check and lock acquisition.  The OS lock itself
    is released when the context exits or the process terminates.
    """

    def __init__(self, path=None):
        default_root = os.getenv("LOCALAPPDATA") or str(Path.home())
        self.path = Path(path or Path(default_root) / "Binding" / "sender-agent.lock")
        self._handle = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.path.open("a+b")
        try:
            if self.path.stat().st_size == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError:
                    raise SenderInstanceBusy("已有另一个 Binding 发送执行端在运行") from None
            else:
                import fcntl
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    raise SenderInstanceBusy("已有另一个 Binding 发送执行端在运行") from None
            self._handle = handle
            return self
        except Exception:
            handle.close()
            raise

    def __exit__(self, exc_type, exc_value, traceback):
        handle, self._handle = self._handle, None
        if handle is None:
            return False
        try:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()
        return False


def normalize_base_url(value):
    """Restrict the credential-bearing sender protocol to this computer."""
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError("Binding 地址必须是本机 HTTP(S) 地址")
    if any(ord(char) <= 32 or ord(char) == 127 for char in value) or "\\" in value:
        raise ValueError("Binding 地址格式不正确")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise ValueError("Binding 地址格式不正确") from None
    if (parsed.scheme not in ("http", "https")
            or parsed.hostname not in ("localhost", "127.0.0.1")
            or parsed.username is not None or parsed.password is not None
            or parsed.path not in ("", "/") or parsed.query or parsed.fragment
            or "?" in value or "#" in value
            or parsed.netloc.endswith(":")
            or (port is not None and not 1 <= port <= 65535)):
        raise ValueError("Binding 执行端只支持 localhost 或 127.0.0.1，地址不能包含账号、路径或查询参数")
    # Pin localhost to IPv4 loopback rather than relying on host-file or DNS
    # resolution. Binding publishes this exact address on the Windows host.
    host = "127.0.0.1"
    authority = host if port is None else f"{host}:{port}"
    return f"{parsed.scheme}://{authority}"


def _outcome(value):
    if not isinstance(value, dict) or type(value.get("id")) is not int or value["id"] < 1:
        raise ValueError("发送结果的任务标识不正确")
    status, error = value.get("status"), value.get("error", "")
    if status not in ("sent", "failed", "unknown") or not isinstance(error, str) or len(error) > 2000:
        raise ValueError("发送结果格式不正确")
    return {"id": value["id"], "status": status, "error": error}


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


class SenderClient:
    """Small bearer client that never follows redirects or system proxies."""

    def __init__(self, base_url, token, *, timeout=20, opener=None):
        self.base_url = normalize_base_url(base_url)
        if (not isinstance(token, str) or not 1 <= len(token) <= 512
                or any(ord(char) < 33 or ord(char) > 126 for char in token)):
            raise ValueError("执行端令牌格式不正确")
        if type(timeout) not in (int, float) or not 0 < timeout <= 120:
            raise ValueError("执行端请求超时必须在 0–120 秒之间")
        self._token = token
        self.instance_id = None
        self.timeout = timeout
        self._opener = opener or build_opener(ProxyHandler({}), _NoRedirect())

    def __repr__(self):
        return f"SenderClient(base_url={self.base_url!r})"

    def _request(self, path, payload=None):
        body = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {"Accept": "application/json", "Authorization": f"Bearer {self._token}"}
        if self.instance_id is not None:
            if not isinstance(self.instance_id, str) or not re.fullmatch(r'[A-Za-z0-9-]{1,128}', self.instance_id):
                raise ValueError('执行端实例标识无效')
            headers['X-Binding-Agent-ID'] = self.instance_id
        if body is not None:
            headers["Content-Type"] = "application/json"
        request = Request(self.base_url + path, data=body, headers=headers,
                          method="GET" if body is None else "POST")
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                if not 200 <= response.status < 300:
                    raise SenderTransportError("Binding 返回了异常响应状态")
                raw = response.read(MAX_RESPONSE + 1)
                if len(raw) > MAX_RESPONSE:
                    raise SenderTransportError("Binding 响应超过执行端读取限制")
                value = json.loads(raw.decode("utf-8"))
                if not isinstance(value, dict):
                    raise SenderTransportError("Binding 响应不是 JSON 对象")
                return value
        except HTTPError as error:
            code = error.code
            error.close()
            if code == 401:
                message = "本机执行端未配对或令牌已失效"
            elif 300 <= code < 400:
                message = "Binding 请求被重定向，执行端已拒绝转发凭据"
            elif code == 400:
                message = "Binding 拒绝了执行端请求，请核对任务状态"
            elif code == 409:
                message = '其他执行端正在持有发送会话，请等待其停止或心跳过期'
            else:
                message = f"Binding 请求失败（HTTP {code}）"
            exception = {401: SenderTokenRejected, 409: SenderLeaseLost}.get(code, SenderTransportError)
            error = exception(message)
            if code == 400 and path == "/api/agent/finish":
                # DeliveryQueue rejects a result when an operator has already
                # reconciled it or put it back in the queue.  Preserve this
                # distinction so OutcomeOutbox can quarantine the old local
                # evidence instead of blocking all later work.
                error._outcome_conflict = True
            raise error from None
        except (URLError, OSError, HTTPException):
            raise SenderTransportError("无法连接本机 Binding，待恢复后继续回报结果") from None
        except (ValueError, UnicodeError):
            raise SenderTransportError("Binding 返回了无效的 JSON 响应") from None

    def next_job(self, job_id=None):
        if job_id is not None and (type(job_id) is not int or job_id < 1):
            raise ValueError("指定发送任务必须是正整数")
        path = "/api/agent/next" if job_id is None else f"/api/agent/next?job_id={job_id}"
        value = self._request(path)
        if "job" not in value:
            raise SenderTransportError("Binding 响应缺少发送任务字段")
        job = value["job"]
        if job is None:
            return None
        if (not isinstance(job, dict) or type(job.get("id")) is not int or job["id"] < 1
                or job.get("target_channel") not in ("qq", "qq_channel", "xiaohongshu")
                or any(not isinstance(job.get(key), str) or not job[key].strip()
                       for key in ("target_name", "text"))):
            raise SenderTransportError("Binding 返回的发送任务格式不正确")
        if job["target_channel"] != "xiaohongshu" and (
                not isinstance(job.get("target_identifier"), str) or not job["target_identifier"].strip()):
            raise SenderTransportError("Binding 返回的发送任务格式不正确")
        if job["target_channel"] == "xiaohongshu":
            # 标识字段仅为旧协议兼容。执行端和浏览器驱动按群名称定位，
            # 因此缺失或历史值都统一归一为当前任务名称。
            job = dict(job)
            job["target_identifier"] = job["target_name"].strip()
        if job.get('poster_path') is not None and not isinstance(job['poster_path'], str):
            raise SenderTransportError('Binding 返回的图片路径格式不正确')
        if job_id is not None and job["id"] != job_id:
            raise SenderTransportError("Binding 返回了其他任务，已停止执行")
        return job

    def heartbeat(self, state, job_id=None):
        if state not in ('idle', 'sending', 'error', 'stopped'):
            raise ValueError('执行端运行状态无效')
        if job_id is not None and (type(job_id) is not int or job_id < 1):
            raise ValueError('执行端当前任务标识无效')
        value = self._request('/api/agent/heartbeat', {
            'instance_id': self.instance_id, 'state': state, 'job_id': job_id,
        })
        if value.get('ok') is not True:
            raise SenderTransportError('Binding 未确认执行端心跳')
        return value

    def recover(self):
        """Quarantine abandoned claims after local outcomes have been flushed.

        Call only while holding AgentInstanceLock and before starting another
        desktop operation. Recovery never makes these jobs sendable again.
        """
        value = self._request("/api/agent/recover", {})
        recovered = value.get("recovered")
        if (not isinstance(recovered, list)
                or any(type(job_id) is not int or job_id < 1 for job_id in recovered)
                or len(recovered) != len(set(recovered))):
            raise SenderTransportError("Binding 未确认中断任务的恢复结果，已停止领取任务")
        return recovered

    def xhs_command(self):
        result = self._request('/api/agent/xiaohongshu/command')
        if 'command' not in result:
            raise SenderTransportError('Binding 响应缺少小红书命令')
        command = result['command']
        if command is not None and (not isinstance(command, dict) or set(command) != {'id', 'action'}
                or type(command['id']) is not int or command['id'] < 1 or command['action'] not in ('open_login', 'check')):
            raise SenderTransportError('Binding 小红书命令格式不正确')
        return command

    def xhs_report(self, report):
        result = self._request('/api/agent/xiaohongshu/report', report)
        if result.get('ok') is not True:
            raise SenderTransportError('Binding 未确认小红书检查状态')
        return result

    def xhs_finish(self, outcome):
        result = self._request('/api/agent/xiaohongshu/finish', outcome)
        if result.get('ok') is not True or result.get('id') != outcome['id']:
            raise SenderTransportError('Binding 未确认小红书命令结果')
        return result

    def finish(self, result):
        result = _outcome(result)
        try:
            value = self._request("/api/agent/finish", result)
        except SenderTransportError as error:
            if getattr(error, "_outcome_conflict", False):
                raise SenderOutcomeConflict(str(error)) from None
            raise
        if (type(value.get("id")) is not int or value["id"] != result["id"]
                or value.get("status") != result["status"]
                or value.get("last_error") != result["error"]):
            raise SenderTransportError("Binding 未确认这条发送结果，已保留本机回报记录")
        return value


class OutcomeOutbox:
    """Persist outcomes before network reporting, preserving the first result.

    One sender process should own an outbox at a time. SQLite transactions keep
    each record durable across restarts; connections are closed per operation.
    ``flush`` only reports outcomes and never invokes a desktop driver.
    """

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS sender_outcomes (
                job_id INTEGER PRIMARY KEY, stage TEXT NOT NULL,
                status TEXT NOT NULL, error TEXT NOT NULL,
                created_at TEXT NOT NULL
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS sender_outcome_quarantine (
                job_id INTEGER PRIMARY KEY, status TEXT NOT NULL,
                error TEXT NOT NULL, reason TEXT NOT NULL,
                created_at TEXT NOT NULL, quarantined_at TEXT NOT NULL
            )""")

    def _connect(self):
        # Connection context managers commit but do not close; closing is
        # explicit in each public method so Windows can move or back up files.
        return sqlite3.connect(self.path, timeout=10)

    def begin(self, job_id):
        result = _outcome({"id": job_id, "status": "unknown", "error": INTERRUPTED_ERROR})
        db = self._connect()
        try:
            with db:
                try:
                    db.execute("INSERT INTO sender_outcomes VALUES (?,?,?,?,?)",
                               (result["id"], "started", result["status"], result["error"],
                                datetime.now(timezone.utc).isoformat(timespec="seconds")))
                except sqlite3.IntegrityError:
                    raise OutcomeConflict("任务已有本机执行记录，必须先回报或核对，不能再次发送") from None
        finally:
            db.close()

    def save(self, result):
        result = _outcome(result)
        db = self._connect()
        try:
            with db:
                row = db.execute("SELECT stage,status,error FROM sender_outcomes WHERE job_id=?", (result["id"],)).fetchone()
                if row is None:
                    db.execute("INSERT INTO sender_outcomes VALUES (?,?,?,?,?)",
                               (result["id"], "ready", result["status"], result["error"],
                                datetime.now(timezone.utc).isoformat(timespec="seconds")))
                elif row[0] == "started":
                    db.execute("UPDATE sender_outcomes SET stage='ready',status=?,error=? WHERE job_id=?",
                               (result["status"], result["error"], result["id"]))
                elif (row[1], row[2]) != (result["status"], result["error"]):
                    raise OutcomeConflict("任务已保存不同的发送结果，不能覆盖本机回报记录")
        finally:
            db.close()

    def pending(self):
        db = self._connect()
        try:
            return [{"id": row[0], "status": row[1], "error": row[2]}
                    for row in db.execute("SELECT job_id,status,error FROM sender_outcomes ORDER BY created_at,job_id")]
        finally:
            db.close()

    def quarantined(self):
        """Return locally retained outcomes resolved outside this outbox.

        These records are evidence for the operator and are intentionally
        excluded from ``pending`` so a stale acknowledgement cannot stop new
        queue work forever.
        """
        db = self._connect()
        try:
            return [{"id": row[0], "status": row[1], "error": row[2], "reason": row[3]}
                    for row in db.execute(
                        "SELECT job_id,status,error,reason FROM sender_outcome_quarantine "
                        "ORDER BY quarantined_at,job_id")]
        finally:
            db.close()

    def quarantine(self, result, reason):
        """Move one stale outcome to an auditable local quarantine record."""
        result = _outcome(result)
        if not isinstance(reason, str) or not reason or len(reason) > 2000:
            raise ValueError("隔离原因格式不正确")
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        db = self._connect()
        try:
            with db:
                row = db.execute(
                    "SELECT status,error FROM sender_outcomes WHERE job_id=?", (result["id"],)
                ).fetchone()
                if row is None:
                    return False
                if (row[0], row[1]) != (result["status"], result["error"]):
                    raise OutcomeConflict("任务隔离期间本机记录发生变化，请核对发送状态")
                db.execute(
                    "INSERT INTO sender_outcome_quarantine "
                    "(job_id,status,error,reason,created_at,quarantined_at) VALUES (?,?,?,?,?,?) "
                    "ON CONFLICT(job_id) DO UPDATE SET status=excluded.status,error=excluded.error,"
                    "reason=excluded.reason,created_at=excluded.created_at,quarantined_at=excluded.quarantined_at",
                    (result["id"], result["status"], result["error"], reason, now, now),
                )
                deleted = db.execute(
                    "DELETE FROM sender_outcomes WHERE job_id=? AND status=? AND error=?",
                    (result["id"], result["status"], result["error"]),
                ).rowcount
                if deleted != 1:
                    raise OutcomeConflict("任务隔离期间本机记录发生变化，请核对发送状态")
                return True
        finally:
            db.close()

    def flush(self, client):
        """Report and clear acknowledged outcomes; preserve failures to retry."""
        count = 0
        for result in self.pending():
            try:
                client.finish(result)
            except SenderOutcomeConflict as error:
                # The server has an authoritative, newer state.  Quarantine
                # this old result and continue with the remaining outcomes;
                # this path never invokes a desktop driver or resends text.
                self.quarantine(result, str(error)[:2000] or "服务端已人工核对或重试")
                continue
            db = self._connect()
            try:
                with db:
                    deleted = db.execute("DELETE FROM sender_outcomes WHERE job_id=? AND status=? AND error=?",
                                         (result["id"], result["status"], result["error"])).rowcount
                    if deleted != 1:
                        raise OutcomeConflict("任务回报期间本机记录发生变化，请核对发送状态")
            finally:
                db.close()
            count += 1
        return count
