import tempfile
import unittest

from film_share.engine_run_store import EngineRunStore, classify_engine_error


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

    def test_incomplete_preflight_is_waiting_verification_with_next_action(self):
        run_id = self.store.start(task_count=1)
        classification = classify_engine_error('目标目录未核实')
        self.store.finish(run_id, classification['status'], '目标目录未核实',
                          phase=classification['phase'],
                          error_code=classification['error_code'],
                          retryable=classification['retryable'],
                          next_action=classification['next_action'])
        item = self.store.get(run_id)
        self.assertEqual(item['status'], 'waiting_verification')
        self.assertEqual(item['phase'], 'destination_scan')
        self.assertEqual(item['error_code'], 'destination_unverified')
        self.assertEqual(item['retryable'], 1)
        self.assertTrue(item['next_action'])

    def test_invalid_source_remains_hard_failure(self):
        classification = classify_engine_error('来源链接已失效，跳过本轮')
        self.assertEqual(classification['status'], 'failed')
        self.assertFalse(classification['retryable'])

    def test_finish_derives_safe_task_results_from_explicit_engine_failure(self):
        run_id = self.store.start(task_count=2, task_context=[
            {'task_uid': 'one', 'taskname': '任务甲', 'account_name': '账号甲',
             'savepath': '/甲'},
            {'task_uid': 'two', 'taskname': '任务乙', 'account_name': '账号乙',
             'savepath': '/乙'},
        ])
        self.store.append(run_id, '⚠️《任务乙》执行异常：目标目录未核实\n')
        self.store.finish(run_id, 'waiting_verification', '目标目录未核实',
                          phase='destination_scan', error_code='destination_unverified',
                          retryable=True, next_action='刷新网盘目录后重试')
        item = self.store.get(run_id)
        self.assertEqual(len(item['task_results']), 2)
        failed = next(row for row in item['task_results'] if row['task_uid'] == 'two')
        self.assertEqual(failed['status'], 'waiting_verification')
        self.assertEqual(failed['error_code'], 'destination_unverified')
        self.assertTrue(failed['retryable'])
        self.assertNotIn('/甲', str(item['task_results']))

    def test_batch_skip_output_does_not_claim_each_task_succeeded(self):
        run_id = self.store.start(task_count=2, task_context=[
            {'task_uid': 'one', 'taskname': '任务甲', 'account_name': '账号甲', 'savepath': '/甲'},
            {'task_uid': 'two', 'taskname': '任务乙', 'account_name': '账号乙', 'savepath': '/乙'},
        ])
        self.store.append(run_id, '任务不在运行周期内，跳过\n')
        self.store.finish(run_id, 'success')
        item = self.store.get(run_id)
        self.assertEqual({row['status'] for row in item['task_results']}, {'unknown'})
        self.assertTrue(all(row['error_code'] == 'task_result_unmatched' for row in item['task_results']))
        self.assertEqual(item['status'], 'unknown')

    def test_account_skip_output_promotes_batch_to_unknown(self):
        run_id = self.store.start(task_count=1, task_context=[{'task_uid': 'one', 'taskname': '甲'}])
        self.store.append(run_id, '❌ 无法找到匹配的账户，跳过任务\n')
        self.store.finish(run_id, 'success')
        item = self.store.get(run_id)
        self.assertEqual(item['status'], 'unknown')
        self.assertEqual(item['task_results'][0]['status'], 'unknown')

    def test_duplicate_task_names_do_not_share_an_exception(self):
        run_id = self.store.start(task_count=2, task_context=[
            {'task_uid': 'one', 'taskname': '同名', 'account_name': '账号甲', 'savepath': '/甲'},
            {'task_uid': 'two', 'taskname': '同名', 'account_name': '账号乙', 'savepath': '/乙'},
        ])
        self.store.append(run_id, '《同名》执行异常：目标目录未核实\n')
        self.store.finish(run_id, 'failed', '目标目录未核实')
        item = self.store.get(run_id)
        self.assertTrue(all(row['status'] == 'unknown' for row in item['task_results']))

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
