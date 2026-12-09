import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path

from film_share.web_store import WebStore


class SqliteRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'web.sqlite3'

    def tearDown(self):
        self.temp.cleanup()

    def test_web_store_uses_wal_and_busy_timeout(self):
        with WebStore(self.path) as store:
            self.assertEqual(store.db.execute('PRAGMA journal_mode').fetchone()[0].lower(), 'wal')
            self.assertEqual(store.db.execute('PRAGMA busy_timeout').fetchone()[0], 10000)

    def test_reader_can_progress_while_writer_holds_transaction(self):
        with WebStore(self.path):
            writer = sqlite3.connect(self.path, timeout=1, check_same_thread=False)
            reader = sqlite3.connect(self.path, timeout=1, check_same_thread=False)
            writer.execute('BEGIN EXCLUSIVE')
            writer.execute("INSERT INTO activity(action,detail) VALUES ('writer','pending')")
            result = {}

            def read_snapshot():
                try:
                    result['count'] = reader.execute('SELECT COUNT(*) FROM activity').fetchone()[0]
                except Exception as error:
                    result['error'] = error

            thread = threading.Thread(target=read_snapshot)
            thread.start()
            thread.join(timeout=1)
            self.assertFalse(thread.is_alive(), 'WAL reader remained blocked by writer')
            self.assertNotIn('error', result)
            self.assertEqual(result['count'], 0)
            writer.rollback()
            writer.close()
            reader.close()

    def test_cleanup_bounds_diagnostic_history_and_preserves_business_tables(self):
        with WebStore(self.path) as store, store.db:
            store.db.executemany('INSERT INTO activity(action,detail) VALUES (?,?)',
                                 [('test', str(index)) for index in range(7)])
            store.db.executemany(
                '''INSERT INTO engine_runs(task_count,status,stage,created_at,updated_at)
                   VALUES (?,?,?,?,?)''',
                [(1, 'success', 'finished', f'2026-01-01T00:00:0{index}Z',
                  f'2026-01-01T00:00:0{index}Z') for index in range(7)])
            store.db.execute(
                '''INSERT INTO settings(key,value) VALUES (?,?)''',
                ('business_setting', '"preserved"'))
            deleted = store.cleanup_history(activity_limit=3, engine_run_limit=2)
            self.assertEqual(deleted, {'activity': 4, 'engine_runs': 5})
            self.assertEqual(store.db.execute('SELECT COUNT(*) FROM activity').fetchone()[0], 3)
            self.assertEqual(store.db.execute('SELECT COUNT(*) FROM engine_runs').fetchone()[0], 2)
            self.assertEqual(store.db.execute('SELECT value FROM settings WHERE key=?', ('business_setting',)).fetchone()[0], '"preserved"')

    def test_cleanup_rejects_invalid_limits(self):
        with WebStore(self.path) as store:
            with self.assertRaises(ValueError):
                store.cleanup_history(activity_limit=0)
            with self.assertRaises(ValueError):
                store.cleanup_history(engine_run_limit=True)


if __name__ == '__main__':
    unittest.main()
