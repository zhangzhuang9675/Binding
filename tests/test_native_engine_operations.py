"""Exercise native run/sync boundaries without subprocesses or filesystem writes."""
import copy
import tempfile
import threading
import types
import unittest
from unittest.mock import patch

from integrations import cas_admin_bridge as bridge
from tests.test_cas_admin_bridge import FakeApp, config


class NativeOperations(unittest.TestCase):
    def setUp(self):
        self.current = config()
        self.body = {}
        self.calls = []
        self.authenticated = True
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.env = {'is_login': lambda: self.authenticated,
                    '_config_lock': threading.Lock(),
                    '_reload_config_data': lambda: self.current,
                    'DATAFILES_DIR': self.temp.name}
        self.app = FakeApp()
        self.app.view_functions.update({
            'run_script_now': lambda: self.calls.append(copy.deepcopy(self.body)) or {'success': True},
            'save_sync_tasks': lambda: self.calls.append(copy.deepcopy(self.body)) or {'success': True}})
        request = types.SimpleNamespace(get_json=lambda silent=True: self.body)
        flask = types.SimpleNamespace(jsonify=lambda **kw: kw, request=request)
        with patch.dict('sys.modules', {'flask': flask}):
            bridge.register_routes(self.app, self.env)

    def run_native(self):
        return self.app.routes['/api/binding/admin/run']()

    def prepare_run(self):
        visible = bridge.public_state({}, self.current)
        self.body = {'revision': visible['revision'], 'tasklist': [visible['config']['tasklist'][1]]}

    def test_manual_run_restores_selected_task_secret_without_mutating_configuration(self):
        self.prepare_run()
        self.assertTrue(self.run_native()['success'])
        saved = self.calls[0]['tasklist'][0]
        self.assertEqual(saved['addition']['openlist']['password'], 'fixture-second-secret')
        self.assertNotIn('_binding_ref', saved)
        self.assertNotIn('revision', self.calls[0])
        self.assertEqual(self.current, config())

    def test_stale_run_and_empty_all_are_rejected_before_execution(self):
        for body, status in (({}, 400), ({'tasklist': [], 'revision': bridge.revision(self.current)}, 400),
                             ({'tasklist': [config()['tasklist'][0]], 'revision': 'stale'}, 409)):
            self.body = body
            self.assertEqual(self.run_native()[1], status)
        self.assertEqual(self.calls, [])

    def test_disabled_account_and_invalid_source_never_fall_back_or_execute(self):
        for mutate in (lambda: self.current['accounts'][0].update(enabled=False),
                       lambda: self.current['tasklist'][1].update(shareurl_ban='fixture-expired')):
            self.current = config()
            mutate()
            self.prepare_run()
            self.assertEqual(self.run_native()[1], 400)
        self.assertEqual(self.calls, [])

    def test_verified_manual_retry_reaches_current_run_handler_without_resuming_plan(self):
        self.current['tasklist'][1]['shareurl_ban'] = 'old-empty'
        self.prepare_run()
        self.body['retry_paused'] = True
        captured = []
        self.app.view_functions['run_script_now'] = lambda: captured.append(copy.deepcopy(self.body)) or {'success': True}
        self.assertTrue(self.run_native()['success'])
        expected = config()['tasklist'][1]
        self.assertEqual(captured, [{'tasklist': [expected]}])
        self.assertEqual(self.current['tasklist'][1], {**expected, 'shareurl_ban': 'old-empty'})

    def test_retry_rejects_edited_source_removed_marker_and_duplicate_selection(self):
        self.current['tasklist'][1]['shareurl_ban'] = 'old-empty'
        for change in ('source', 'marker', 'duplicate'):
            self.prepare_run()
            self.body['retry_paused'] = True
            row = self.body['tasklist'][0]
            if change == 'source':
                row['shareurl'] += 'update'
            elif change == 'marker':
                row.pop('shareurl_ban')
            else:
                self.body['tasklist'].append(dict(row))
            self.assertEqual(self.run_native()[1], 400)
        self.assertEqual(self.calls, [])

    def test_run_requires_authentication_even_for_push_test(self):
        self.authenticated = False
        self.body = {'quark_test': True}
        self.assertEqual(self.run_native()[1], 401)
        self.assertEqual(self.calls, [])

    def test_manual_only_task_runs_once_with_its_saved_schedule_still_paused(self):
        self.current['tasklist'][1]['runweek'] = []
        self.prepare_run()
        self.assertTrue(self.run_native()['success'])
        self.assertNotIn('runweek', self.calls[0]['tasklist'][0])
        self.assertEqual(self.current['tasklist'][1]['runweek'], [])

    def test_explicit_push_test_preserves_saved_configuration_behavior(self):
        self.body = {'quark_test': True}
        self.assertTrue(self.run_native()['success'])
        self.assertEqual(self.calls, [{'quark_test': True}])

    def sync(self, **overrides):
        task = {'task_id': 'sync-fixture', 'taskname': 'Fixture sync', 'source_dir': 'source',
                'dest_dir': 'dest', 'sync_mode': 'incremental', 'match_mode': 'full_name',
                'cron': '0 2 * * *'}
        task.update(overrides)
        self.body = {'sync_tasks': [task]}
        return self.app.view_functions['save_sync_tasks']()

    def test_sync_valid_save_and_boundary_mode_and_cron_rejections(self):
        self.assertTrue(self.sync()['success'])
        for change in ({'dest_dir': '../outside'}, {'dest_dir': 'source/nested'},
                       {'dest_dir': 'source'}, {'match_mode': 'invalid'}, {'cron': 'bad'},
                       {'regex_filter': '['}):
            with self.subTest(change=change):
                self.assertEqual(self.sync(**change)[1], 400)
        self.assertEqual(len(self.calls), 1)

    def test_referenced_sync_task_cannot_be_deleted(self):
        self.current['tasklist'][0]['sync_task_config'] = {
            'enable': True, 'sync_task_id': 'sync-fixture'}
        self.body = {'sync_tasks': []}
        self.assertEqual(self.app.view_functions['save_sync_tasks']()[1], 400)
        self.assertEqual(self.calls, [])


if __name__ == '__main__':
    unittest.main()
