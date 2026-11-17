import sqlite3
import tempfile
import unittest
from contextlib import closing
from unittest.mock import patch

from film_share.web_store import WEB_SCHEMA_COMPONENT, WEB_SCHEMA_VERSION, WebStore
from film_share.remote_library import RemoteLibrary


class ReliabilitySchemaMigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = self.temp.name + '/web.sqlite3'

    def _create_v4_database(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript('''
                CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE groups (
                    id INTEGER PRIMARY KEY, channel TEXT NOT NULL, identifier TEXT NOT NULL,
                    name TEXT NOT NULL, enabled INTEGER NOT NULL,
                    UNIQUE(channel, identifier)
                );
                CREATE TABLE activity (
                    id INTEGER PRIMARY KEY, created TEXT NOT NULL,
                    action TEXT NOT NULL, detail TEXT NOT NULL
                );
                CREATE TABLE schema_migrations (
                    component TEXT NOT NULL, version INTEGER NOT NULL,
                    applied_at TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY(component, version)
                );
                CREATE TABLE transfer_task_links (
                    id INTEGER PRIMARY KEY, service TEXT NOT NULL, fingerprint TEXT NOT NULL,
                    task_key TEXT NOT NULL, work_key TEXT NOT NULL, resource_id INTEGER NOT NULL,
                    drive TEXT NOT NULL, account TEXT NOT NULL, share_url TEXT NOT NULL,
                    save_path TEXT NOT NULL, confirmed_at TEXT NOT NULL DEFAULT '',
                    UNIQUE(service, fingerprint, work_key, resource_id)
                );
                CREATE TABLE integration_repairs (
                    id INTEGER PRIMARY KEY, kind TEXT NOT NULL, service TEXT NOT NULL,
                    resource_id INTEGER NOT NULL, work_key TEXT NOT NULL,
                    payload TEXT NOT NULL DEFAULT '{}', status TEXT NOT NULL DEFAULT 'pending_core',
                    attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL DEFAULT '',
                    UNIQUE(kind, service, resource_id, work_key)
                );
                CREATE TABLE remote_accounts (
                    service TEXT NOT NULL, drive TEXT NOT NULL, account TEXT NOT NULL,
                    enabled INTEGER NOT NULL, present INTEGER NOT NULL, linked INTEGER NOT NULL,
                    status TEXT NOT NULL, generation INTEGER NOT NULL DEFAULT 0,
                    issue TEXT NOT NULL DEFAULT '', last_sync TEXT,
                    scanned INTEGER NOT NULL DEFAULT 0, accessible INTEGER NOT NULL DEFAULT 0,
                    account_fingerprint TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY(service, drive, account)
                );
                CREATE TABLE remote_queue (
                    service TEXT NOT NULL, drive TEXT NOT NULL, account TEXT NOT NULL,
                    generation INTEGER NOT NULL, fid TEXT NOT NULL, path TEXT NOT NULL,
                    depth INTEGER NOT NULL, status TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY(service, drive, account, generation, fid)
                );
                INSERT INTO groups(id, channel, identifier, name, enabled)
                    VALUES (7, 'qq', 'group-1', '保留的群', 1);
                INSERT INTO transfer_task_links(
                    id, service, fingerprint, task_key, work_key, resource_id,
                    drive, account, share_url, save_path
                ) VALUES (9, 'svc', 'task-fp', 'task-1', 'work-1', 11,
                    'quark', 'account-a', 'https://share.invalid/1', '/影视');
                INSERT INTO remote_accounts(
                    service, drive, account, enabled, present, linked, status
                ) VALUES ('svc', 'quark', 'account-a', 1, 1, 1, 'complete');
                INSERT INTO remote_queue(
                    service, drive, account, generation, fid, path, depth, status
                ) VALUES ('svc', 'quark', 'account-a', 1, '0', '/', 0, 'pending');
                INSERT INTO schema_migrations(component, version)
                    VALUES ('web_store', 1), ('web_store', 2), ('web_store', 3), ('web_store', 4);
            ''')

    @staticmethod
    def _columns(db, table):
        return {row[1] for row in db.execute(f'PRAGMA table_info({table})')}

    @staticmethod
    def _indexes(db, table):
        return {row[1]: bool(row[2]) for row in db.execute(f'PRAGMA index_list({table})')}

    def test_v4_database_migrates_in_order_and_preserves_existing_rows(self):
        self._create_v4_database()

        with WebStore(self.path) as store:
            self.assertEqual(store.schema_versions(), list(range(1, WEB_SCHEMA_VERSION + 1)))
            self.assertEqual(store.db.execute('SELECT name FROM groups WHERE id=7').fetchone()[0], '保留的群')
            self.assertEqual(store.db.execute('SELECT save_path FROM transfer_task_links WHERE id=9').fetchone()[0], '/影视')
            self.assertEqual(store.db.execute('SELECT COUNT(*) FROM remote_accounts').fetchone()[0], 1)
            self.assertEqual(store.db.execute('SELECT COUNT(*) FROM remote_queue').fetchone()[0], 1)

            self.assertTrue({
                'transfer_runs', 'transfer_run_events', 'source_link_health',
                'source_repair_attempts', 'destination_snapshots',
                'destination_snapshot_entries',
                'auto_selection_control', 'auto_selection_runs', 'auto_selection_items',
            } <= {
                row[0] for row in store.db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            })
            self.assertIn('operation_key', self._columns(store.db, 'transfer_runs'))
            self.assertTrue(self._indexes(store.db, 'transfer_runs').get('transfer_runs_operation_key'))
            self.assertIn('run_id', self._columns(store.db, 'transfer_run_events'))
            self.assertIn('source_url', self._columns(store.db, 'source_link_health'))
            self.assertIn('candidate_source_url', self._columns(store.db, 'source_repair_attempts'))
            self.assertIn('snapshot_id', self._columns(store.db, 'destination_snapshot_entries'))
            self.assertIn('last_request_at', self._columns(store.db, 'remote_accounts'))
            self.assertIn('last_success_at', self._columns(store.db, 'remote_accounts'))
            self.assertIn('backoff_until', self._columns(store.db, 'remote_accounts'))
            self.assertIn('consecutive_failures', self._columns(store.db, 'remote_accounts'))
            self.assertIn('last_error_code', self._columns(store.db, 'remote_accounts'))
            self.assertIn('next_retry_at', self._columns(store.db, 'remote_queue'))
            self.assertTrue(self._indexes(store.db, 'auto_selection_runs').get('auto_selection_one_active'))
            self.assertIn('selected_day', self._columns(store.db, 'auto_selection_items'))

    def test_v10_auto_selection_migration_rollback_preserves_v9_candidates(self):
        original = WebStore._apply_migration
        def stop_at_v9(store, version):
            if version == 10:
                raise RuntimeError('stop at v9')
            original(store, version)
        with patch.object(WebStore, '_apply_migration', stop_at_v9):
            with self.assertRaises(RuntimeError):
                WebStore(self.path)
        # An actual v9 database is represented without relying on today's
        # constructor, so upgrade rollback is exercised over committed rows.
        with patch('film_share.web_store.WEB_SCHEMA_VERSION', 9):
            with WebStore(self.path) as store:
                store.db.execute("INSERT INTO resource_candidates(candidate_key,title,url) VALUES ('key','保留的候选','https://example.invalid/1')")
                store.db.commit()
        def fail_after_v10(store, version):
            original(store, version)
            if version == 10:
                raise RuntimeError('migration failed')
        with patch.object(WebStore, '_apply_migration', fail_after_v10):
            with self.assertRaises(RuntimeError):
                WebStore(self.path)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT title FROM resource_candidates').fetchone()[0], '保留的候选')
            self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name='auto_selection_items'").fetchone())
            self.assertEqual(db.execute('SELECT MAX(version) FROM schema_migrations').fetchone()[0], 9)
        with WebStore(self.path) as store:
            self.assertEqual(store.schema_versions()[-1], WEB_SCHEMA_VERSION)

    def test_reopening_is_idempotent_without_duplicate_indexes_or_migrations(self):
        self._create_v4_database()
        with WebStore(self.path) as store:
            first_tables = store.db.execute(
                "SELECT name, sql FROM sqlite_master WHERE type IN ('table', 'index') ORDER BY name"
            ).fetchall()
            first_migrations = store.db.execute(
                'SELECT component, version, COUNT(*) FROM schema_migrations GROUP BY component, version'
            ).fetchall()
        with WebStore(self.path) as store:
            second_tables = store.db.execute(
                "SELECT name, sql FROM sqlite_master WHERE type IN ('table', 'index') ORDER BY name"
            ).fetchall()
            second_migrations = store.db.execute(
                'SELECT component, version, COUNT(*) FROM schema_migrations GROUP BY component, version'
            ).fetchall()
        self.assertEqual(first_tables, second_tables)
        self.assertEqual(first_migrations, second_migrations)
        self.assertEqual(len(second_migrations), WEB_SCHEMA_VERSION)

    def test_future_schema_is_rejected_before_opening(self):
        self._create_v4_database()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                'INSERT INTO schema_migrations(component, version) VALUES (?, ?)',
                (WEB_SCHEMA_COMPONENT, WEB_SCHEMA_VERSION + 1),
            )
        with self.assertRaisesRegex(ValueError, '版本高于当前程序支持范围'):
            WebStore(self.path)

    def test_schema_does_not_persist_credentials_or_access_codes(self):
        with WebStore(self.path) as store:
            rows = store.db.execute(
                "SELECT name, sql FROM sqlite_master WHERE type='table' AND name IN "
                "('transfer_runs', 'transfer_run_events', 'source_link_health', "
                "'source_repair_attempts', 'destination_snapshots', "
                "'destination_snapshot_entries')"
            ).fetchall()
        ddl = '\n'.join(row[1].lower() for row in rows)
        for forbidden in ('token', 'cookie', 'access_code', 'password', 'secret'):
            self.assertNotIn(forbidden, ddl)

    def test_failed_migration_rolls_back_ddl_and_version_marker(self):
        self._create_v4_database()
        original = WebStore._apply_migration

        def fail_after_v6(store, version):
            original(store, version)
            if version == 6:
                raise RuntimeError('synthetic migration failure')

        with patch.object(WebStore, '_apply_migration', fail_after_v6):
            with self.assertRaisesRegex(RuntimeError, 'synthetic migration failure'):
                WebStore(self.path)
        with closing(sqlite3.connect(self.path)) as db:
            names = {row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )}
            versions = [row[0] for row in db.execute(
                'SELECT version FROM schema_migrations WHERE component=? ORDER BY version',
                (WEB_SCHEMA_COMPONENT,)
            )]
        self.assertNotIn('transfer_runs', names)
        self.assertNotIn('source_link_health', names)
        self.assertEqual(versions, [1, 2, 3, 4])

    def test_remote_library_creates_v8_health_columns_on_fresh_database(self):
        RemoteLibrary(self.path, lambda: ('https://cas.invalid', 'test-token'))
        with closing(sqlite3.connect(self.path)) as db:
            account_columns = {row[1] for row in db.execute('PRAGMA table_info(remote_accounts)')}
            queue_columns = {row[1] for row in db.execute('PRAGMA table_info(remote_queue)')}
        self.assertTrue({
            'last_request_at', 'backoff_until', 'consecutive_failures', 'last_error_code'
        } <= account_columns)
        self.assertIn('next_retry_at', queue_columns)


if __name__ == '__main__':
    unittest.main()
