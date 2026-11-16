import unittest
import os
import tempfile
import hashlib
from unittest.mock import patch

from film_share.operations import operations_state
from film_share.web_services import WebApp
from film_share.web_store import WebStore
from film_share.followup import task_key


class FakeClient:
    def __init__(self, result=None, error=None):
        self.result, self.error = result, error

    def operations_state(self):
        if self.error:
            raise self.error
        return self.result


class OperationsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        with patch.dict(os.environ, {}, clear=True):
            self.app = WebApp(self.temp.name)
        self.addCleanup(self.app.deliveries.close)
        self.app.engine = object()
        self.app.credentials = lambda: ('http://engine', 'engine-secret')
        # The normal UI projection may run repair logic and migrate stores.
        # Diagnostics must use their own strictly read-only local projection.
        self.app.state = lambda: self.fail('diagnostics called business state')

    def test_engine_scheduler_state_uses_real_next_run_and_is_redacted(self):
        engine = {'status': 'running', 'scheduler': {'status': 'running', 'next_run_at': '2026-11-16T03:04:05+00:00',
                  'running': False, 'jobs': [{'id': 'task-1', 'kind': 'transfer', 'next_run_at': '2026-11-16T03:04:05+00:00', 'running': False}]},
                  'capabilities': {'followup_management': True, 'owned_shares': True}, 'week_plan': []}
        with patch('film_share.operations.CasClient', return_value=FakeClient(engine)):
            result = operations_state(self.app)
        self.assertEqual(result['scheduler']['next_run_at'], '2026-11-16T03:04:05+00:00')
        self.assertFalse(result['scheduler']['running'])
        self.assertNotIn('engine-secret', str(result))
        self.assertNotIn('http://engine', str(result))

    def test_scheduler_connection_failure_is_unknown_and_workers_are_independent(self):
        with patch('film_share.operations.CasClient', return_value=FakeClient(error=OSError('private secret'))):
            result = operations_state(self.app)
        self.assertEqual(result['engine']['status'], 'unknown')
        self.assertEqual(result['engine']['error_code'], 'engine_unreachable')
        self.assertEqual(result['components']['followup']['status'], 'idle')
        self.assertEqual(result['components']['notifications']['status'], 'idle')
        self.assertNotIn('private secret', str(result))

    def test_diagnostics_never_run_normal_state_or_mutate_database(self):
        with WebStore(self.app.web_path) as store:
            store.update({'resource_sources': [{'id': 'disabled', 'enabled': False}],
                          'sender_token_hash': 'secret-hash'})
        before = hashlib.sha256(self.app.web_path.read_bytes()).hexdigest()
        with patch('film_share.operations.CasClient', return_value=FakeClient({'scheduler': {}})):
            result = operations_state(self.app)
        self.assertEqual(result['setup'][2]['status'], 'pending')
        self.assertEqual(result['setup'][-1]['status'], 'pending')
        self.assertTrue(result['setup'][-1]['paired'])
        self.assertNotIn('secret-hash', str(result))
        self.assertEqual(hashlib.sha256(self.app.web_path.read_bytes()).hexdigest(), before)

    def test_external_engine_diagnostics_are_unknown_without_bridge_not_unconfigured(self):
        self.app.engine = None
        with patch('film_share.operations.CasClient', return_value=FakeClient(error=OSError('unavailable'))):
            result = operations_state(self.app)
        self.assertEqual(result['components']['engine']['status'], 'unknown')

    def test_complete_snapshot_progress_is_kept_separate_from_schedule(self):
        service = self.app.service_id()
        from contextlib import closing
        with closing(self.app.followups.connect()) as db, db:
            db.execute("INSERT INTO followups(service,account,path,work_key,status,payload) VALUES(?,'q','/fixture','work','active',?)",
                (service, '{"title":"作品","drive":"quark","work_key":"work","task":{"taskname":"计划任务"},"episodes":[1,2],"last_checked":"2026-11-16T01:00:00Z"}'))
        with patch('film_share.operations.CasClient', return_value=FakeClient({'scheduler': {}, 'week_plan': []})):
            result = operations_state(self.app)
        self.assertEqual(result['verified_progress'], [])
        self.app.followups.destination_snapshots.capture(service=service, work_key='work', followup_id=1,
            drive='quark', account='q', normalized_path='/fixture', task_key=task_key({'taskname': '计划任务'}),
            complete=True, episode_numbers=[1, 2])
        with WebStore(self.app.web_path) as store, store.db:
            store.db.execute("INSERT INTO catalog_titles(service,drive,account,folder_id,path,title,revision) VALUES(?,'quark','q','folder','/fixture','新正式片名',1)", (service,))
            store.db.execute("INSERT INTO remote_accounts(service,drive,account,enabled,linked,present,status,account_fingerprint) VALUES(?,'quark','q',1,1,1,'complete','')", (service,))
            store.db.execute("INSERT INTO remote_folders(service,drive,account,account_fingerprint,fid,name,path) VALUES(?,'quark','q','','folder','原目录','/fixture')", (service,))
        with patch('film_share.operations.CasClient', return_value=FakeClient({'scheduler': {}, 'week_plan': []})):
            result = operations_state(self.app)
        self.assertEqual(result['verified_progress'][0]['episodes'], [1, 2])
        self.assertEqual(result['verified_progress'][0]['title'], '新正式片名')
        self.app.followups.destination_snapshots.capture(service=service, work_key='work', followup_id=1,
            drive='quark', account='q', normalized_path='/fixture', task_key=task_key({'taskname': '计划任务'}),
            complete=False, entries=[{'path': 'E03.mkv', 'fid': '3', 'name': 'E03.mkv', 'size': 100}], episode_numbers=[1, 2, 3])
        with patch('film_share.operations.CasClient', return_value=FakeClient({'scheduler': {}, 'week_plan': []})):
            result = operations_state(self.app)
        self.assertEqual(result['verified_progress'], [])
        self.assertNotIn('/fixture', str(result))


if __name__ == '__main__':
    unittest.main()
