import tempfile
import unittest

from film_share.engine_run_store import EngineRunStore


class EngineRunStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = EngineRunStore(self.temp.name + '/web.sqlite3')
        self.addCleanup(self.temp.cleanup)

    def test_run_lifecycle_keeps_bounded_log_and_redacted_summary(self):
        run_id = self.store.start(task_count=2)
        self.store.append(run_id, 'token=secret\nfirst\n')
        self.store.append(run_id, 'second\n' + ('x' * 120000))
        self.store.finish(run_id, 'success')
        item = self.store.get(run_id)
        self.assertEqual(item['status'], 'success')
        self.assertLessEqual(len(item['log_tail']), 100000)
        self.assertNotIn('secret', item['log_tail'])
        self.assertEqual(self.store.list(limit=1)[0]['id'], run_id)

    def test_run_keeps_safe_task_context_for_per_task_history(self):
        run_id = self.store.start(task_count=1, task_context=[{
            'task_uid': 'task-1', 'taskname': '示例任务', 'account_name': '账号',
            'drive_type': 'quark', 'savepath': '/影视/示例',
            'shareurl': 'https://pan.quark.cn/s/private', 'cookie': 'PRIVATE-COOKIE',
        }])
        item = self.store.get(run_id)
        self.assertEqual(item['task_context'], [{
            'task_uid': 'task-1', 'taskname': '示例任务', 'account_name': '账号',
            'drive_type': 'quark', 'savepath': '/影视/示例',
        }])
        self.assertNotIn('PRIVATE-COOKIE', str(item))

    def test_unknown_finish_is_recoverable(self):
        run_id = self.store.start(task_count=1)
        self.store.finish(run_id, 'unknown', '连接中断')
        self.assertEqual(self.store.get(run_id)['status'], 'unknown')

    def test_recover_stale_running_rows_as_unknown(self):
        run_id = self.store.start(task_count=1)
        from film_share.web_store import WebStore
        with WebStore(self.temp.name + '/web.sqlite3') as store, store.db:
            store.db.execute(
                "UPDATE engine_runs SET updated_at='2000-01-01T00:00:00.000Z' WHERE id=?",
                (run_id,),
            )
        self.assertEqual(self.store.recover_stale(1), 1)
        item = self.store.get(run_id)
        self.assertEqual(item['status'], 'unknown')
        self.assertEqual(item['stage'], 'recovered')


if __name__ == '__main__':
    unittest.main()
