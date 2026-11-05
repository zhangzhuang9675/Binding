"""Local web configuration. Never expose all settings to an API response."""
import json
import sqlite3
from pathlib import Path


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
        """)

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
