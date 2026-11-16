import sqlite3
import tempfile
import unittest
from contextlib import closing

from film_share.source_health import SourceHealthStore


class SourceHealthStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = SourceHealthStore(self.temp.name + '/web.sqlite3')
        self.common = dict(service='svc', followup_id=4, work_key='work-1', drive='quark',
                           account='account-a', account_fingerprint='fp-a',
                           source_url='https://pan.quark.cn/s/old')

    def test_health_upsert_keeps_latest_status_and_progress(self):
        first = self.store.record(**self.common, status='unavailable', error_code='timeout',
                                  error='暂时不可用', confirmed_progress={'episodes': [1, 2]})
        self.assertEqual(first['status'], 'unavailable')
        second = self.store.record(**self.common, status='invalid', confirmed_progress={'episodes': [1, 2, 3]})
        self.assertEqual(second['status'], 'invalid')
        self.assertEqual(self.store.get(4, service='svc')['confirmed_progress']['episodes'], [1, 2, 3])

    def test_repair_candidates_are_unique_until_resolved(self):
        repair_args = {key: value for key, value in self.common.items() if key != 'source_url'}
        repair_args['old_source_url'] = self.common['source_url']
        repair = self.store.start_repair(**repair_args, old_task_key='old-task')
        same = self.store.start_repair(**repair_args, old_task_key='old-task')
        self.assertEqual(repair['id'], same['id'])
        candidate = self.store.record_candidate(repair['id'], candidate_resource_id=9,
                                                 candidate_source_url='https://pan.quark.cn/s/new',
                                                 summary={'episodes': [1, 2, 3]}, result='candidate_verified', verified=True)
        self.assertEqual(candidate['result'], 'candidate_verified')
        self.assertEqual(len(self.store.repair_state(4, service='svc')), 1)
        self.store.record_candidate(repair['id'], result='source_replaced', verified=True)
        next_repair = self.store.start_repair(**repair_args, old_task_key='old-task')
        self.assertNotEqual(next_repair['id'], repair['id'])

    def test_store_does_not_write_credentials(self):
        self.store.record(**self.common, status='invalid', error='token=private')
        with closing(sqlite3.connect(self.temp.name + '/web.sqlite3')) as db:
            ddl = db.execute("SELECT sql FROM sqlite_master WHERE name='source_link_health'").fetchone()[0].lower()
            row = db.execute('SELECT last_error FROM source_link_health').fetchone()[0]
        self.assertNotIn('token', ddl)
        self.assertEqual(row, 'token=private')

    def test_legacy_truncated_repair_json_remains_readable(self):
        repair_args = {key: value for key, value in self.common.items() if key != 'source_url'}
        repair_args['old_source_url'] = self.common['source_url']
        repair = self.store.start_repair(**repair_args, old_task_key='old-task')
        with closing(sqlite3.connect(self.temp.name + '/web.sqlite3')) as db, db:
            db.execute('UPDATE source_repair_attempts SET candidate_summary=? WHERE id=?', ('{"broken":', repair['id']))
        current = self.store.repair_state(4, service='svc')[0]
        self.assertEqual(current['candidate_summary'], {'truncated': True})

    def test_non_object_repair_json_is_normalized(self):
        repair_args = {key: value for key, value in self.common.items() if key != 'source_url'}
        repair_args['old_source_url'] = self.common['source_url']
        repair = self.store.start_repair(**repair_args, old_task_key='old-task')
        with closing(sqlite3.connect(self.temp.name + '/web.sqlite3')) as db, db:
            db.execute('UPDATE source_repair_attempts SET candidate_summary=? WHERE id=?', ('[]', repair['id']))
        current = self.store.repair_state(4, service='svc')[0]
        self.assertEqual(current['candidate_summary'], {'truncated': True})


if __name__ == '__main__':
    unittest.main()
