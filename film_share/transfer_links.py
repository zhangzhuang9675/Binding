"""Binding-owned links between works and transfer tasks.

The transfer engine owns task dictionaries.  This module stores only the
controlled identity fields needed to associate a task with a work, and only
returns a small, redacted task summary to callers.
"""
import hashlib
import re
import sqlite3
from contextlib import closing

from .episodes import MAX_EPISODES, pattern_start_episode
from .followup import association_versions, source_start_episodes, task_key as _task_key
from .remote_library import account_fingerprint, service_identity
from .resources import ordered_drive_sources
from .web_store import WebStore


def _path(value):
    if not isinstance(value, str):
        return ""
    value = re.sub(r"/+", "/", value.strip())
    if not value:
        return ""
    if value and not value.startswith("/"):
        value = "/" + value
    return value.rstrip("/") or "/"


def _text(value):
    return value.strip() if isinstance(value, str) else ""


class TransferLinks:
    def __init__(self, web_path, credentials, task_reader):
        self.path = str(web_path)
        self.credentials = credentials
        self.task_reader = task_reader
        # WebStore performs the idempotent schema migration for standalone
        # users as well as the WebApp startup path.
        with WebStore(self.path):
            pass

    def service(self):
        return service_identity(*self.credentials())

    @staticmethod
    def fingerprint(drive, account, shareurl, savepath):
        """Hash only the non-secret task identity fields."""
        value = "\0".join((_text(drive), _text(account), _text(shareurl), _path(savepath)))
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    @staticmethod
    def task_key(task):
        return _task_key(task)

    _association_versions = staticmethod(association_versions)

    @staticmethod
    def _tasks(data):
        if isinstance(data, dict):
            if "tasklist" in data or "tasks" in data:
                data = data.get("tasklist", data.get("tasks", []))
            elif any(key in data for key in ("taskname", "shareurl", "savepath")):
                data = [data]
            else:
                data = []
        return list(data) if isinstance(data, (list, tuple)) else []

    @staticmethod
    def _accounts(data):
        if not isinstance(data, dict):
            return {}
        return {item.get("name"): item for item in data.get("accounts", [])
                if isinstance(item, dict) and isinstance(item.get("name"), str)}

    def _read_tasks(self):
        if callable(self.task_reader):
            return self._tasks(self.task_reader())
        reader = getattr(self.task_reader, "read_data", None)
        return self._tasks(reader()) if callable(reader) else []

    def _service_and_tasks(self):
        service = self.service()
        if callable(self.task_reader):
            data = self.task_reader()
        else:
            reader = getattr(self.task_reader, "read_data", None)
            data = reader() if callable(reader) else []
        accounts = self._accounts(data)
        return service, self._tasks(data), accounts, data

    @staticmethod
    def _account_fingerprint(data, drive, account):
        if not isinstance(data, dict) or 'accounts' not in data:
            return None
        rows = [item for item in data.get('accounts', []) if isinstance(item, dict)
                and item.get('name') == account and item.get('drive_type', 'quark') == drive]
        if len(rows) != 1 or rows[0].get('enabled', True) is not True:
            return ''
        return account_fingerprint(rows[0])

    @staticmethod
    def _folder_values(folder):
        if isinstance(folder, dict):
            return (_text(folder.get("drive")), _text(folder.get("account")), _path(folder.get("path")))
        return (_text(getattr(folder, "drive", "")), _text(getattr(folder, "account", "")),
                _path(getattr(folder, "path", "")))

    @staticmethod
    def _submission_values(row):
        if not isinstance(row, dict) and not hasattr(row, "keys"):
            return "", "", "", "", ""
        get = row.get
        return (_text(get("work_key")), _text(get("drive")), _text(get("account")),
                _text(get("source_url", get("share_url", ""))), _path(get("save_path", get("path", ""))))

    @classmethod
    def _task_summary(cls, task, index, accounts=None):
        accounts = accounts or {}
        account = _text(task.get("account_name", task.get("account", "")))
        account_row = accounts.get(account, {})
        drive = _text(task.get("drive", task.get("drive_type", account_row.get("drive_type", ""))))
        if drive not in ("baidu", "quark"):
            drive = ""
        source = _text(task.get("shareurl", task.get("share_url", task.get("source_url", ""))))
        path = _path(task.get("savepath", task.get("save_path", task.get("path", ""))))
        key = _text(task.get("task_key")) or cls.task_key(task)
        start = pattern_start_episode(task.get("pattern")) if "pattern" in task else task.get("start_episode")
        return {"index": index, "task_index": index, "task_key": key,
                "name": _text(task.get("taskname", task.get("name", ""))),
                "drive": drive, "account": account, "source_url": source,
                "start_episode": start if type(start) is int and 1 <= start <= MAX_EPISODES else None,
                "save_path": path, "path": path}

    @staticmethod
    def _resource_urls(resource, drive):
        """Return every source URL for a drive, including legacy records."""
        if not isinstance(resource, dict):
            return set()
        urls = set()
        legacy = _text(resource.get(drive + "_url", resource.get(drive + "_share_url", "")))
        if legacy:
            urls.add(legacy)
        for source in resource.get('source_links') or ():
            if isinstance(source, dict) and source.get('drive') == drive:
                value = _text(source.get('url', source.get('source_url', source.get('shareurl', ''))))
                if value:
                    urls.add(value)
        return urls

    @staticmethod
    def _infer_drive(source_url):
        source_url = _text(source_url).lower()
        if "pan.baidu.com" in source_url:
            return "baidu"
        if "pan.quark.cn" in source_url:
            return "quark"
        return ""

    @staticmethod
    def _resource_path(resource, drive):
        if not isinstance(resource, dict):
            return ""
        return _path(resource.get(drive + "_path", resource.get(drive + "_save_path", "")))

    def candidates(self, work_key, resource, tasks, folders, submissions):
        """Return exact task candidates with no engine secrets or payloads."""
        if not isinstance(resource, dict):
            return []
        service = self.service()
        with closing(sqlite3.connect(self.path, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            linked = [dict(row) for row in db.execute(
                "SELECT * FROM transfer_task_links WHERE service=? AND work_key=? ORDER BY id", (service, work_key))]
        # Caller snapshots may be raw task dictionaries or already-redacted summaries.
        account_data = {}
        account_snapshot = None
        if isinstance(tasks, dict):
            account_data = self._accounts(tasks)
            account_snapshot = tasks
        raw_tasks = self._tasks(tasks)
        folder_values = [self._folder_values(item) for item in folders or ()]
        submission_values = [self._submission_values(item) for item in submissions or ()]
        result = []
        linked_by_fingerprint = {row["fingerprint"]: row for row in linked}
        resolved_linked = set()
        for index, task in enumerate(raw_tasks):
            if not isinstance(task, dict):
                continue
            item = self._task_summary(task, index, account_data)
            drive = item["drive"]
            if not drive:
                drive = self._infer_drive(item["source_url"])
                item["drive"] = drive
            if drive not in ("baidu", "quark"):
                continue
            expected_urls = self._resource_urls(resource, drive)
            expected_path = self._resource_path(resource, drive)
            expected_account = _text(resource.get(drive + "_account"))
            matching_account = bool(expected_account and expected_account == item["account"])
            fingerprint = self.fingerprint(drive, item["account"], item["source_url"], item["save_path"])
            linked_row = linked_by_fingerprint.get(fingerprint)
            current_account_fingerprint = self._account_fingerprint(account_snapshot, drive, item["account"])
            linked_current = bool(linked_row and (
                current_account_fingerprint is None
                or (current_account_fingerprint and linked_row["account_fingerprint"] == current_account_fingerprint)))
            matching_folder = any(d == drive and a == item["account"] and p == item["save_path"]
                                   for d, a, p in folder_values if p and item["save_path"])
            matching_submission = any(w == work_key and d == drive and a == item["account"]
                                      and p == item["save_path"]
                                      for w, d, a, u, p in submission_values)
            source_match = item["source_url"] in expected_urls
            if not linked_row and not source_match and not matching_submission and not matching_folder:
                continue  # source URL or an exact local evidence row is required
            if expected_path and item["save_path"] != expected_path and not (linked_row or matching_folder or matching_submission):
                continue
            reason = "source_and_account" if matching_account else "source_url"
            if matching_submission:
                reason = "submission"
            elif matching_folder:
                reason = "confirmed_folder"
            stale_link = bool(linked_row and (
                (linked_row["task_key"] != item["task_key"] and linked_row["task_key"] not in self._association_versions(task))
                or not linked_current))
            if linked_current:
                reason = "confirmed"
                resolved_linked.add(fingerprint)
            expected_starts = source_start_episodes(resource, drive, item["source_url"])
            if not expected_starts:
                expected_starts = {source.get("start_episode") for source in resource.get("source_links") or ()
                                   if isinstance(source, dict) and source.get("drive") == drive} or {None}
            start_mismatch = expected_starts != {item["start_episode"]}
            result.append({**item, "match_reason": "confirmed_stale" if stale_link else reason,
                           **({"review_reason": "start_episode_mismatch"} if start_mismatch else {}),
                           "needs_review": stale_link or start_mismatch or not (linked_current or matching_submission
                                                               or matching_folder or matching_account)})
        for row in linked:
            if row["fingerprint"] in resolved_linked:
                continue
            result.append({"index": None, "task_index": None, "task_key": row["task_key"],
                           "name": "", "drive": row["drive"], "account": row["account"],
                           "source_url": row["share_url"], "save_path": row["save_path"],
                           "path": row["save_path"], "match_reason": "confirmed_stale",
                           "needs_review": True})
        resolved = []
        for drive in ("baidu", "quark"):
            choices = [item for item in result if item["drive"] == drive]
            confirmed = [item for item in choices if item["match_reason"] == "confirmed"]
            stale = [item for item in choices if item["match_reason"] == "confirmed_stale"]
            # Prior confirmations rank above new candidates only on their own
            # drive. Stale confirmations stay visible until explicitly reviewed.
            if confirmed:
                choices = confirmed + stale
            ambiguous = len(choices) > 1
            for item in choices:
                item["needs_review"] = bool(item.get("needs_review")) or ambiguous
            resolved.extend(choices)
        result = resolved
        return result

    def confirm(self, resource_id, work_key, task, task_key, *, expected_account_fingerprint=None):
        if type(resource_id) is not int or resource_id < 1 or not isinstance(work_key, str) or not work_key:
            raise ValueError("作品或资源标识不正确")
        if not isinstance(task, dict) or not isinstance(task_key, str) or task_key != self.task_key(task):
            raise ValueError("任务已变化，请刷新任务列表后重新选择")
        current = self._read_tasks()
        if not current or not any(isinstance(item, dict) and self.task_key(item) == task_key for item in current):
            raise ValueError("任务已变化，请刷新任务列表后重新选择")
        service, tasks, accounts, data = self._service_and_tasks()
        if expected_account_fingerprint is not None and sum(
                isinstance(item, dict) and self.task_key(item) == task_key for item in tasks) != 1:
            raise ValueError("任务已经变化，请刷新后重试")
        summary = self._task_summary(task, None, accounts)
        if not summary["drive"]:
            summary["drive"] = self._infer_drive(summary["source_url"])
        if summary["drive"] not in ("baidu", "quark") or not summary["account"] or not summary["source_url"]:
            raise ValueError("任务缺少可关联的网盘来源")
        account_identity = self._account_fingerprint(data, summary['drive'], summary['account'])
        if expected_account_fingerprint is not None and account_identity != expected_account_fingerprint:
            raise ValueError("任务账号身份已变化，请重新核对")
        if account_identity == '':
            raise ValueError("任务账号未启用、身份无法核实或名称不唯一")
        # Standalone callers from older integrations may expose only a task
        # list. Keep their existing manual-confirmation behavior, while the
        # integrated engine path always supplies and stores the fingerprint.
        account_identity = account_identity or ''
        path = summary["save_path"]
        if path in ("", "/") or not path.startswith("/") or ".." in path.split("/"):
            raise ValueError("请为作品使用独立的绝对保存目录")
        fingerprint = self.fingerprint(summary["drive"], summary["account"], summary["source_url"], path)
        with WebStore(self.path) as store, store.db:
            store.db.execute("""INSERT INTO transfer_task_links
                (service,fingerprint,task_key,work_key,resource_id,drive,account,account_fingerprint,share_url,save_path)
                VALUES (?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(service,fingerprint,work_key,resource_id) DO UPDATE SET
                task_key=excluded.task_key,drive=excluded.drive,account=excluded.account,
                account_fingerprint=excluded.account_fingerprint,
                share_url=excluded.share_url,save_path=excluded.save_path,
                confirmed_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')""",
                (service, fingerprint, task_key, work_key, resource_id, summary["drive"],
                 summary["account"], account_identity, summary["source_url"], path))
        return {**summary, "service": service, "work_key": work_key, "resource_id": resource_id,
                "fingerprint": fingerprint, "confirmed": True}

    def associations(self, work_key):
        service = self.service()
        with closing(sqlite3.connect(self.path, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            rows = [dict(row) for row in db.execute(
                "SELECT * FROM transfer_task_links WHERE service=? AND work_key=? ORDER BY id", (service, work_key))]
        return {"work_key": work_key, "tasks": [
            {"resource_id": row["resource_id"], "task_key": row["task_key"], "drive": row["drive"],
             "account": row["account"], "source_url": row["share_url"], "save_path": row["save_path"],
             "confirmed_at": row["confirmed_at"]} for row in rows]}

    def current_for_resources(self, service, resources, read_data):
        """Project confirmed links for these registrations from one live task snapshot."""
        result = {row['id']: {'tasks': [], 'stale_count': 0} for row in resources}
        if not resources or not service:
            return result
        scopes = {(row['work_key'], row['id']) for row in resources}
        work_keys = sorted({key for key, _ in scopes})
        placeholders = ','.join('?' for _ in work_keys)
        with closing(sqlite3.connect(self.path, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            links = [row for row in db.execute(
                f'SELECT * FROM transfer_task_links WHERE service=? AND work_key IN ({placeholders}) ORDER BY id',
                (service, *work_keys)) if (row['work_key'], row['resource_id']) in scopes]
        if not links:
            return result
        priorities = {(resource['id'], drive, source['url']): source['source_priority']
                      for resource in resources if isinstance(resource, dict)
                      for drive in ('baidu', 'quark') for source in ordered_drive_sources(resource, drive)}
        return self.project_confirmed_links(links, result, read_data(), priorities=priorities)

    @classmethod
    def project_confirmed_links(cls, links, result, data, *, priorities=None):
        """Match confirmed rows against a single engine configuration."""
        if not isinstance(data, dict) or not isinstance(data.get('tasklist'), list):
            raise ValueError('无法核对当前转存任务')
        accounts = cls._accounts(data)
        wanted = {row['task_key'] for row in links}
        current = {}
        for task in data['tasklist']:
            if not isinstance(task, dict):
                continue
            for key in cls._association_versions(task):
                if key in wanted:
                    # Two indistinguishable engine tasks cannot identify one confirmed task.
                    current[key] = None if key in current else cls._task_summary(task, None, accounts)
        identities = {(row['drive'], row['account']) for row in links}
        versions = {identity: cls._account_fingerprint(data, *identity) for identity in identities}
        for row in links:
            group = result[row['resource_id']]
            task = current.get(row['task_key'])
            drive = row['drive']
            version = versions[drive, row['account']]
            if (task and version and version == row['account_fingerprint']
                    and drive == (task['drive'] or cls._infer_drive(task['source_url']))
                    and row['fingerprint'] == cls.fingerprint(drive, task['account'], task['source_url'], task['save_path'])):
                item = {'drive': drive, 'name': task['name'], 'task_key': task['task_key']}
                if priorities and (rank := priorities.get((row['resource_id'], drive, row['share_url']))):
                    item['source_priority'] = rank
                group['tasks'].append(item)
            else:
                group['stale_count'] += 1
        if priorities:
            for group in result.values():
                group['tasks'].sort(key=lambda item: (item['drive'], item.get('source_priority', float('inf'))))
        return result

    def work_associations(self, work_key):
        """Compatibility name for the WebApp aggregate projection hook."""
        return self.associations(work_key)
