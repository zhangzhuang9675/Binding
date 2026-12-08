import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from contextlib import closing

from film_share.transfer_runs import RunBusy, TransferRunStore


class TransferRunStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = TransferRunStore(self.temp.name + '/web.sqlite3')
        self.args = dict(
            service='svc', work_key='work-1', resource_id=3, drive='quark',
            account='account-a', account_fingerprint='fp-a',
            source_url='https://pan.quark.cn/s/source', save_path='/影视/作品',
            mode='once', action='run_once',
        )

    def test_start_is_idempotent_and_explicit_retry_gets_new_attempt(self):
        first = self.store.start(**self.args)
        reused = self.store.start(**self.args)
        self.assertEqual(first['id'], reused['id'])
        self.assertTrue(reused['reused'])
        retry = self.store.start(**self.args, retry=True)
        self.assertEqual(retry['attempt_no'], 2)
        self.assertNotEqual(first['id'], retry['id'])

    def test_active_destination_lease_blocks_other_operation(self):
        self.store.start(**self.args)
        other = dict(self.args, source_url='https://pan.quark.cn/s/other')
        with self.assertRaises(RunBusy):
            self.store.start(**other)

    def test_events_are_bounded_and_redacted(self):
        run = self.store.start(**self.args)
        self.store.event(run['id'], 'dispatch', 'Bearer abc token=secret-value',
                         {'token': 'private', 'message': 'safe'})
        detail = self.store.get(run['id'], include_events=True)
        event = detail['events'][-1]
        self.assertNotIn('secret-value', event['message'])
        self.assertNotIn('private', event['data'])
        self.assertLessEqual(len(event['message']), 1000)

    def test_unknown_is_terminal_and_cannot_be_overwritten(self):
        run = self.store.start(**self.args)
        finished = self.store.finish(run['id'], 'unknown', error_code='response_unclear',
                                     error_message='响应未明确，不会自动重试')
        self.assertEqual(finished['status'], 'unknown')
        with self.assertRaisesRegex(ValueError, '已结束'):
            self.store.finish(run['id'], 'success')
        self.assertFalse(self.store.heartbeat(run['id']))
        self.assertEqual(finished['state']['actions'], ['reconcile'])
        self.assertTrue(finished['state']['needs_review'])

    def test_stale_running_is_aborted_without_replay(self):
        run = self.store.start(**self.args)
        self.assertTrue(self.store.heartbeat(run['id']))
        stale = datetime.now(timezone.utc) - timedelta(minutes=10)
        with closing(sqlite3.connect(self.temp.name + '/web.sqlite3')) as db, db:
            db.execute('UPDATE transfer_runs SET heartbeat_at=?,status=? WHERE id=?',
                       (stale.isoformat().replace('+00:00', 'Z'), 'running', run['id']))
        self.assertEqual(self.store.recover_stale(lease_seconds=120), 1)
        self.assertEqual(self.store.get(run['id'])['status'], 'aborted')
        self.assertEqual(self.store.get(run['id'])['state']['actions'], ['review'])

    def test_list_returns_only_safe_summary(self):
        run = self.store.start(**self.args, task_summary_hash='hash')
        rows = self.store.list(work_key='work-1')
        self.assertEqual(rows[0]['id'], run['id'])
        self.assertNotIn('task_summary_hash', rows[0])
        self.assertNotIn('account_fingerprint', rows[0])
        self.assertNotIn('token=', rows[0].get('source_url', ''))


if __name__ == '__main__':
    unittest.main()
