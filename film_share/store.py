import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .models import Drive, Folder, TRANSFER_STATES, TransferRequest, Work


def _request_key(request: TransferRequest) -> tuple:
    return (request.work_key, request.drive.value, request.account, request.source_url, request.save_path)


def _target_key(request: TransferRequest) -> tuple:
    return (request.work_key, request.drive.value, request.account, request.save_path)


class Store:
    def __init__(self, path: str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=10)
        self.db.execute("PRAGMA foreign_keys=ON")
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version > 1:
            self.db.close()
            raise ValueError("数据库版本高于当前程序支持范围")
        with self.db:
            self.db.executescript("""
                BEGIN IMMEDIATE;
                CREATE TABLE IF NOT EXISTS works (
                    key TEXT PRIMARY KEY, title TEXT NOT NULL, year INTEGER, season INTEGER
                );
                CREATE TABLE IF NOT EXISTS folders (
                    drive TEXT NOT NULL, account TEXT NOT NULL, folder_id TEXT NOT NULL,
                    name TEXT NOT NULL, path TEXT NOT NULL,
                    PRIMARY KEY (drive, account, folder_id)
                );
                CREATE TABLE IF NOT EXISTS work_folders (
                    work_key TEXT NOT NULL REFERENCES works(key),
                    drive TEXT NOT NULL, account TEXT NOT NULL, folder_id TEXT NOT NULL,
                    PRIMARY KEY (work_key, drive, account, folder_id),
                    FOREIGN KEY (drive, account, folder_id) REFERENCES folders(drive, account, folder_id)
                );
                CREATE TABLE IF NOT EXISTS transfers (
                    work_key TEXT NOT NULL REFERENCES works(key), drive TEXT NOT NULL,
                    account TEXT NOT NULL, source_url TEXT NOT NULL, save_path TEXT NOT NULL,
                    status TEXT NOT NULL,
                    PRIMARY KEY (work_key, drive, account, source_url, save_path)
                );
                CREATE UNIQUE INDEX IF NOT EXISTS transfer_target
                    ON transfers(work_key, drive, account, save_path);
                CREATE TABLE IF NOT EXISTS resource_submissions (
                    service TEXT NOT NULL, drive TEXT NOT NULL, account TEXT NOT NULL,
                    save_path TEXT NOT NULL, work_key TEXT NOT NULL REFERENCES works(key),
                    source_url TEXT NOT NULL, mode TEXT NOT NULL, status TEXT NOT NULL,
                    scheduled INTEGER NOT NULL DEFAULT 0,
                    start_episode INTEGER,
                    reserved_at TEXT,
                    PRIMARY KEY(service, drive, account, save_path),
                    UNIQUE(service, drive, account, work_key)
                );
                PRAGMA user_version=1;
            """)
            if 'start_episode' not in {row[1] for row in self.db.execute('PRAGMA table_info(resource_submissions)')}:
                self.db.execute('ALTER TABLE resource_submissions ADD COLUMN start_episode INTEGER')
            if 'reserved_at' not in {row[1] for row in self.db.execute('PRAGMA table_info(resource_submissions)')}:
                self.db.execute('ALTER TABLE resource_submissions ADD COLUMN reserved_at TEXT')
                self.db.execute("UPDATE resource_submissions SET reserved_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE reserved_at IS NULL")

    def upsert_work(self, work: Work) -> None:
        with self.db:
            self.db.execute(
                "INSERT INTO works VALUES (?, ?, ?, ?) ON CONFLICT(key) DO UPDATE SET title=excluded.title, year=excluded.year, season=excluded.season",
                (work.key, work.title, work.year, work.season),
            )

    def upsert_folder(self, folder: Folder) -> None:
        with self.db:
            self.db.execute(
                "INSERT INTO folders VALUES (?, ?, ?, ?, ?) ON CONFLICT(drive, account, folder_id) DO UPDATE SET name=excluded.name, path=excluded.path",
                (folder.drive.value, folder.account, folder.folder_id, folder.name, folder.path),
            )

    def confirm_link(self, work_key: str, drive: Drive, account: str, folder_id: str) -> None:
        try:
            with self.db:
                self.db.execute("INSERT OR IGNORE INTO work_folders VALUES (?, ?, ?, ?)", (work_key, drive.value, account, folder_id))
        except sqlite3.IntegrityError:
            raise ValueError("作品或文件夹不存在，不能建立对应关系") from None

    @staticmethod
    def _folder(row: tuple) -> Folder:
        return Folder(Drive(row[0]), *row[1:])

    def all_folders(self) -> tuple[Folder, ...]:
        return tuple(self._folder(row) for row in self.db.execute("SELECT drive, account, folder_id, name, path FROM folders ORDER BY drive, account, path"))

    def folders_for(self, work_key: str) -> tuple[Folder, ...]:
        rows = self.db.execute("""
            SELECT f.drive, f.account, f.folder_id, f.name, f.path
            FROM folders f JOIN work_folders w USING (drive, account, folder_id)
            WHERE w.work_key=? ORDER BY f.drive, f.account, f.path
        """, (work_key,))
        return tuple(self._folder(row) for row in rows)

    def reserve_transfer(self, request: TransferRequest) -> bool:
        with self.db:
            cursor = self.db.execute("INSERT OR IGNORE INTO transfers VALUES (?, ?, ?, ?, ?, 'reserved')", _request_key(request))
        return cursor.rowcount == 1

    def set_transfer_status(self, request: TransferRequest, status: str) -> None:
        if status not in TRANSFER_STATES:
            raise ValueError("未知转存状态")
        with self.db:
            cursor = self.db.execute(
                "UPDATE transfers SET status=? WHERE work_key=? AND drive=? AND account=? AND source_url=? AND save_path=?",
                (status, *_request_key(request)),
            )
            if cursor.rowcount != 1:
                raise KeyError("转存记录不存在")

    def transfer_status(self, request: TransferRequest) -> str | None:
        row = self.db.execute(
            "SELECT status FROM transfers WHERE work_key=? AND drive=? AND account=? AND save_path=?",
            _target_key(request),
        ).fetchone()
        return row[0] if row else None

    def resource_submission(self, request: TransferRequest, service: str) -> dict | None:
        """A changed source/folder cannot bypass an unresolved work reservation."""
        row = self.db.execute("""SELECT work_key,drive,account,source_url,save_path,mode,status,scheduled,start_episode
            FROM resource_submissions WHERE service=? AND drive=? AND account=?
            AND (source_url=? OR save_path=? OR work_key=?)
            ORDER BY CASE WHEN source_url=? THEN 0 ELSE 1 END, save_path LIMIT 1""",
            (service, request.drive.value, request.account, request.source_url,
             request.save_path, request.work_key, request.source_url)).fetchone()
        if row is None:
            return None
        result = dict(zip(('work_key', 'drive', 'account', 'source_url', 'save_path', 'mode', 'status', 'scheduled', 'start_episode'), row))
        result['scheduled'] = bool(result['scheduled'])
        return result

    def prepare_source_fallback(self, request: TransferRequest, service: str, previous_source: str) -> bool:
        """Reuse a failed target reservation for the next ordered source."""
        if not previous_source or previous_source == request.source_url:
            return False
        with self.db:
            changed = self.db.execute("""UPDATE resource_submissions SET source_url=?, start_episode=?, status='failed', scheduled=0
                WHERE service=? AND drive=? AND account=? AND save_path=? AND work_key=?
                AND source_url=? AND status='failed' AND scheduled=0""",
                (request.source_url, request.start_episode, service, request.drive.value, request.account,
                 request.save_path, request.work_key, previous_source)).rowcount
            if changed:
                self.db.execute("""UPDATE transfers SET source_url=?
                    WHERE work_key=? AND drive=? AND account=? AND save_path=? AND source_url=?""",
                    (request.source_url, request.work_key, request.drive.value,
                     request.account, request.save_path, previous_source))
        return changed == 1

    def reserve_resource_submission(self, request: TransferRequest, service: str, mode: str, *, retry_failed=False) -> bool:
        if mode not in ('once', 'watch'):
            raise ValueError('转存执行方式不正确')
        with self.db:
            if retry_failed:
                retried = self.db.execute("""UPDATE resource_submissions SET start_episode=?, status='reserved',scheduled=0,
                    reserved_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')
                    WHERE service=? AND drive=? AND account=? AND save_path=? AND work_key=?
                    AND source_url=? AND mode=? AND status='failed' AND scheduled=0""",
                    (request.start_episode, service, request.drive.value, request.account, request.save_path,
                     request.work_key, request.source_url, mode)).rowcount
                if retried:
                    self.db.execute("UPDATE transfers SET status='reserved' WHERE work_key=? AND drive=? AND account=? AND source_url=? AND save_path=?", _request_key(request))
                return retried == 1
            cursor = self.db.execute("""INSERT OR IGNORE INTO resource_submissions
                (service,drive,account,save_path,work_key,source_url,mode,start_episode,status,reserved_at)
                VALUES (?,?,?,?,?,?,?,?,'reserved',strftime('%Y-%m-%dT%H:%M:%fZ','now'))""",
                (service, request.drive.value, request.account, request.save_path,
                 request.work_key, request.source_url, mode, request.start_episode))
            reserved = cursor.rowcount == 1
            if reserved:
                self.db.execute("INSERT OR IGNORE INTO transfers VALUES (?, ?, ?, ?, ?, 'reserved')", _request_key(request))
        return reserved

    def recover_reserved(self, max_age_seconds=120) -> int:
        if type(max_age_seconds) is not int or max_age_seconds < 1:
            raise ValueError('预留恢复时间不正确')
        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=max_age_seconds)).isoformat(timespec='milliseconds').replace('+00:00', 'Z')
        with self.db:
            rows = self.db.execute("""UPDATE resource_submissions SET status='unknown',scheduled=0
                WHERE status='reserved' AND reserved_at IS NOT NULL AND reserved_at < ?""", (cutoff,)).rowcount
            self.db.execute("""UPDATE transfers SET status='unknown'
                WHERE status='reserved' AND EXISTS (
                    SELECT 1 FROM resource_submissions s
                    WHERE s.work_key=transfers.work_key AND s.drive=transfers.drive
                      AND s.account=transfers.account AND s.save_path=transfers.save_path
                      AND s.status='unknown')""")
        return rows

    def update_resource_submission(self, request: TransferRequest, service: str, status: str, *, scheduled: bool) -> None:
        if status not in TRANSFER_STATES or type(scheduled) is not bool:
            raise ValueError('转存状态不正确')
        with self.db:
            cursor = self.db.execute("""UPDATE resource_submissions SET status=?,scheduled=?
                WHERE service=? AND drive=? AND account=? AND save_path=? AND work_key=? AND source_url=?""",
                (status, int(scheduled), service, request.drive.value, request.account,
                 request.save_path, request.work_key, request.source_url))
            if cursor.rowcount != 1:
                raise KeyError('资源转存记录不存在')
            self.db.execute("""UPDATE transfers SET status=? WHERE work_key=? AND drive=?
                AND account=? AND source_url=? AND save_path=?""", (status, *_request_key(request)))

    def close(self) -> None:
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
