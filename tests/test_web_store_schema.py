import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from film_share.web_store import WEB_SCHEMA_COMPONENT, WEB_SCHEMA_VERSION, WebStore


class WebStoreSchemaTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = self.temp.name + '/web.sqlite3'

    def test_fresh_and_reopened_database_records_current_versions(self):
        with WebStore(self.path) as store:
            self.assertEqual(store.schema_versions(), list(range(1, WEB_SCHEMA_VERSION + 1)))
        with WebStore(self.path) as store:
            self.assertEqual(store.schema_versions(), list(range(1, WEB_SCHEMA_VERSION + 1)))

    def test_legacy_columns_are_migrated_before_versions_are_recorded(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript('''
                CREATE TABLE groups (
                    id INTEGER PRIMARY KEY, channel TEXT NOT NULL, identifier TEXT NOT NULL,
                    name TEXT NOT NULL, enabled INTEGER NOT NULL,
                    UNIQUE(channel, identifier)
                );
                CREATE TABLE transfer_task_links (
                    id INTEGER PRIMARY KEY, service TEXT NOT NULL, fingerprint TEXT NOT NULL,
                    task_key TEXT NOT NULL, work_key TEXT NOT NULL, resource_id INTEGER NOT NULL,
                    drive TEXT NOT NULL, account TEXT NOT NULL, share_url TEXT NOT NULL,
                    save_path TEXT NOT NULL, confirmed_at TEXT NOT NULL DEFAULT ''
                );
            ''')
        with WebStore(self.path) as store:
            self.assertEqual(store.schema_versions(), list(range(1, WEB_SCHEMA_VERSION + 1)))
            groups = {row['name'] for row in store.db.execute('PRAGMA table_info(groups)')}
            links = {row['name'] for row in store.db.execute('PRAGMA table_info(transfer_task_links)')}
            self.assertIn('subchannel', groups)
            self.assertIn('account_fingerprint', links)
            self.assertEqual(store.db.execute(
                'SELECT COUNT(*) FROM schema_migrations WHERE component=?',
                (WEB_SCHEMA_COMPONENT,)).fetchone()[0], WEB_SCHEMA_VERSION)

    def test_legacy_groups_keep_the_current_channel_identifier_uniqueness(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript('''
                CREATE TABLE groups (
                    id INTEGER PRIMARY KEY, channel TEXT NOT NULL, identifier TEXT NOT NULL,
                    name TEXT NOT NULL, enabled INTEGER NOT NULL,
                    UNIQUE(channel, identifier)
                );
                CREATE TABLE transfer_task_links (
                    id INTEGER PRIMARY KEY, service TEXT NOT NULL, fingerprint TEXT NOT NULL,
                    task_key TEXT NOT NULL, work_key TEXT NOT NULL, resource_id INTEGER NOT NULL,
                    drive TEXT NOT NULL, account TEXT NOT NULL, share_url TEXT NOT NULL,
                    save_path TEXT NOT NULL, confirmed_at TEXT NOT NULL DEFAULT ''
                );
                INSERT INTO groups(channel,identifier,name,enabled) VALUES ('qq_channel','channel-1','频道',1);
            ''')
        with WebStore(self.path) as store:
            with self.assertRaises(sqlite3.IntegrityError):
                store.db.execute('INSERT INTO groups(channel,identifier,name,enabled,subchannel) VALUES (?,?,?,?,?)',
                                 ('qq_channel', 'channel-1', '频道重复', 1, 'sub-2'))

    def test_future_database_version_fails_closed(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('''CREATE TABLE schema_migrations (
                component TEXT NOT NULL, version INTEGER NOT NULL,
                applied_at TEXT NOT NULL DEFAULT '', PRIMARY KEY(component, version)
            )''')
            db.execute('INSERT INTO schema_migrations(component, version) VALUES (?, ?)',
                       (WEB_SCHEMA_COMPONENT, WEB_SCHEMA_VERSION + 1))
        with self.assertRaisesRegex(ValueError, '版本高于当前程序支持范围'):
            WebStore(self.path)

        with closing(sqlite3.connect(self.path)) as db:
            tables = {row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertEqual(tables, {'schema_migrations'})

    def test_malformed_schema_precheck_releases_database_file(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('CREATE TABLE schema_migrations (broken TEXT)')
        with self.assertRaises(sqlite3.OperationalError):
            WebStore(self.path)
        renamed = self.temp.name + '/web-after-error.sqlite3'
        Path(self.path).replace(renamed)
        self.assertTrue(Path(renamed).exists())


if __name__ == '__main__':
    unittest.main()
