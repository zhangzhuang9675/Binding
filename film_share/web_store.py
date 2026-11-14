"""Local web configuration. Never expose all settings to an API response."""
import json
import sqlite3
from pathlib import Path


WEB_SCHEMA_COMPONENT = 'web_store'
WEB_SCHEMA_VERSION = 4


class WebStore:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS groups (
                id INTEGER PRIMARY KEY, channel TEXT NOT NULL, identifier TEXT NOT NULL,
                name TEXT NOT NULL, enabled INTEGER NOT NULL,
                UNIQUE(channel, identifier)
            );
            CREATE TABLE IF NOT EXISTS activity (
                id INTEGER PRIMARY KEY, created TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
                action TEXT NOT NULL, detail TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS schema_migrations (
                component TEXT NOT NULL,
                version INTEGER NOT NULL,
                applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                PRIMARY KEY(component, version)
            );
            CREATE TABLE IF NOT EXISTS transfer_task_links (
                id INTEGER PRIMARY KEY,
                service TEXT NOT NULL,
                fingerprint TEXT NOT NULL,
                task_key TEXT NOT NULL,
                work_key TEXT NOT NULL,
                resource_id INTEGER NOT NULL,
                drive TEXT NOT NULL,
                account TEXT NOT NULL,
                account_fingerprint TEXT NOT NULL DEFAULT '',
                share_url TEXT NOT NULL,
                save_path TEXT NOT NULL,
                confirmed_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                UNIQUE(service, fingerprint, work_key, resource_id)
            );
            CREATE INDEX IF NOT EXISTS transfer_task_links_work
                ON transfer_task_links(service, work_key);
            CREATE TABLE IF NOT EXISTS integration_repairs (
                id INTEGER PRIMARY KEY,
                kind TEXT NOT NULL,
                service TEXT NOT NULL,
                resource_id INTEGER NOT NULL,
                work_key TEXT NOT NULL,
                payload TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL DEFAULT 'pending_core',
                attempts INTEGER NOT NULL DEFAULT 0,
                last_error TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                UNIQUE(kind, service, resource_id, work_key)
            );
            CREATE INDEX IF NOT EXISTS integration_repairs_work
                ON integration_repairs(service, work_key, status);
        """)
        # Serialize upgrades: multiple request threads may open an old database.
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            future = self.db.execute(
                'SELECT MAX(version) FROM schema_migrations WHERE component=?',
                (WEB_SCHEMA_COMPONENT,)).fetchone()[0]
            if future is None or future <= WEB_SCHEMA_VERSION:
                columns = {row['name'] for row in self.db.execute('PRAGMA table_info(groups)')}
                if 'subchannel' not in columns:
                    self.db.execute('''CREATE TABLE groups_upgrade (
                        id INTEGER PRIMARY KEY AUTOINCREMENT, channel TEXT NOT NULL,
                        identifier TEXT NOT NULL, name TEXT NOT NULL, enabled INTEGER NOT NULL,
                        subchannel TEXT NOT NULL DEFAULT '', UNIQUE(channel,identifier,subchannel))''')
                    self.db.execute("INSERT INTO groups_upgrade(id,channel,identifier,name,enabled) SELECT id,channel,identifier,name,enabled FROM groups")
                    self.db.execute('DROP TABLE groups')
                    self.db.execute('ALTER TABLE groups_upgrade RENAME TO groups')
                columns = {row['name'] for row in self.db.execute('PRAGMA table_info(transfer_task_links)')}
                if 'account_fingerprint' not in columns:
                    self.db.execute("ALTER TABLE transfer_task_links ADD COLUMN account_fingerprint TEXT NOT NULL DEFAULT ''")
                self.db.executemany(
                    'INSERT OR IGNORE INTO schema_migrations(component,version) VALUES (?,?)',
                    ((WEB_SCHEMA_COMPONENT, version) for version in range(1, WEB_SCHEMA_VERSION + 1)))
        if future is not None and future > WEB_SCHEMA_VERSION:
            self.db.close()
            raise ValueError('网页数据库版本高于当前程序支持范围')

    def schema_versions(self):
        """Return applied web schema versions for diagnostics without private data."""
        return [row['version'] for row in self.db.execute(
            'SELECT version FROM schema_migrations WHERE component=? ORDER BY version',
            (WEB_SCHEMA_COMPONENT,))]

    def settings(self):
        return {row["key"]: json.loads(row["value"]) for row in self.db.execute("SELECT key,value FROM settings")}

    def update(self, values):
        with self.db:
            self.db.executemany("INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                                ((key, json.dumps(value, ensure_ascii=False)) for key, value in values.items()))

    def event(self, action, detail):
        with self.db:
            self.db.execute("INSERT INTO activity(action,detail) VALUES (?,?)", (action, detail))

    def groups(self):
        return [{**dict(row), "enabled": bool(row["enabled"])} for row in self.db.execute("SELECT * FROM groups ORDER BY id")]

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.db.close()
