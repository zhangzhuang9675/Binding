"""Isolated native configuration-boundary regressions; no real engine or drive."""
import copy
import os
from pathlib import Path
import sys
import tempfile
import threading
import types
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from integrations import cas_admin_bridge as bridge


def task(name, account='primary', credential='fixture-task-secret'):
    return {'task_uid': f'uid-{name}', 'taskname': name,
            'shareurl': f'https://pan.quark.cn/s/{name}', 'savepath': f'/shows/{name}',
            'account_name': account,
            'addition': {'openlist': {'password': credential, 'mount_path': f'/{name}'}}}


def config():
    return {'accounts': [{'name': 'primary', 'drive_type': 'quark', 'enabled': True,
                          'cookie': 'fixture-account-secret', 'default': True}],
            'tasklist': [task('first', credential='fixture-first-secret'),
                         task('second', credential='fixture-second-secret')],
            'plugins': {'openlist': {'token': 'fixture-plugin-secret'}},
            'unrelated': {'keep': ['unknown', 'settings']}}


class TaskSecrets(unittest.TestCase):
    def setUp(self):
        self.current = config()
        self.visible = bridge.public_state({}, self.current)['config']

    def test_public_tasks_have_distinct_bindings_and_masked_credentials(self):
        rows = self.visible['tasklist']
        self.assertTrue(all(isinstance(row.get('_binding_ref'), str) for row in rows))
        self.assertNotEqual(rows[0].get('_binding_ref'), rows[1].get('_binding_ref'))
        self.assertEqual(rows[0]['_binding_task_key'], bridge.revision(self.current['tasklist'][0]))
        self.assertNotIn('fixture-first-secret', str(self.visible))
        self.assertEqual(rows[0]['addition']['openlist']['password'], bridge.KEEP_SECRET)
        self.assertEqual(self.current, config())

    def test_public_state_identifies_database_as_authoritative_config(self):
        with tempfile.TemporaryDirectory() as temp:
            config_path = Path(temp) / 'quark_config.json'
            config_path.write_text('{}', encoding='utf-8')
            (Path(temp) / 'sync_records.db').touch()
            state = bridge.public_state({'CONFIG_PATH': str(config_path)}, self.current)
        self.assertEqual(state['config_source']['authority'], 'sync_records.db')
        self.assertEqual(state['config_source']['fallback'], 'quark_config.json')
        self.assertNotIn(str(config_path), str(state))

    def test_public_state_reports_json_when_database_is_absent(self):
        with tempfile.TemporaryDirectory() as temp:
            config_path = Path(temp) / 'quark_config.json'
            state = bridge.public_state({'CONFIG_PATH': str(config_path)}, self.current)
        self.assertEqual(state['config_source']['authority'], 'quark_config.json')

    def test_token_timestamp_and_boolean_flags_keep_their_types(self):
        self.current['accounts'][0]['_token_updated_at'] = 1794211200.5
        self.current['accounts'][0]['token_refresh_enabled'] = True
        visible = bridge.public_state({}, self.current)['config']
        account = visible['accounts'][0]
        self.assertEqual(account['_token_updated_at'], 1794211200.5)
        self.assertIs(account['token_refresh_enabled'], True)
        saved = bridge.merge_patch(self.current, {'accounts': visible['accounts']})
        self.assertEqual(saved['accounts'][0]['cookie'], 'fixture-account-secret')

    def test_deleting_and_reordering_tasks_keeps_their_own_secrets(self):
        first, second = self.visible['tasklist']
        for incoming, expected in (([second], ['fixture-second-secret']),
                                   ([second, first], ['fixture-second-secret', 'fixture-first-secret'])):
            with self.subTest(order=[row['taskname'] for row in incoming]):
                updated = bridge.merge_patch(self.current, {'tasklist': incoming})
                self.assertEqual([row['addition']['openlist']['password'] for row in updated['tasklist']], expected)
                self.assertTrue(all('_binding_ref' not in row for row in updated['tasklist']))
                self.assertTrue(all('_binding_task_key' not in row for row in updated['tasklist']))
                self.assertEqual(updated['unrelated'], self.current['unrelated'])

    def test_copy_is_bound_to_source_even_when_name_and_uid_change(self):
        source = copy.deepcopy(self.visible['tasklist'][1])
        source.update(taskname='copied', task_uid='uid-copied', savepath='/shows/copied')
        updated = bridge.merge_patch(self.current, {'tasklist': [source, self.visible['tasklist'][0]]})
        self.assertEqual(updated['tasklist'][0]['addition']['openlist']['password'], 'fixture-second-secret')

    def test_new_unbound_task_cannot_inherit_an_indexed_secret(self):
        row = copy.deepcopy(self.visible['tasklist'][0])
        row.pop('_binding_ref', None)
        row.update(taskname='new', task_uid='uid-new')
        with self.assertRaises(ValueError):
            bridge.merge_patch(self.current, {'tasklist': [row]})

    def test_unknown_or_malformed_task_binding_is_rejected(self):
        for ref in ('task:999', 'not-a-task', True, 0):
            with self.subTest(ref=ref):
                row = copy.deepcopy(self.visible['tasklist'][0])
                row['_binding_ref'] = ref
                with self.assertRaises(ValueError):
                    bridge.merge_patch(self.current, {'tasklist': [row]})

    def test_new_task_can_supply_new_credentials_without_a_binding(self):
        updated = bridge.merge_patch(self.current, {'tasklist': [task('new', credential='fixture-new-secret')]})
        self.assertEqual(updated['tasklist'][0]['addition']['openlist']['password'], 'fixture-new-secret')


class AccountReferences(unittest.TestCase):
    def test_unknown_or_invalid_account_never_silently_becomes_default(self):
        for account in ('missing', ['primary'], 7):
            with self.subTest(account=account), self.assertRaises(ValueError):
                bridge.merge_patch(config(), {'tasklist': [task('new', account=account)]})

    def test_both_explicit_auto_forms_remain_usable(self):
        for account in ('', 'auto'):
            with self.subTest(account=account):
                updated = bridge.merge_patch(config(), {'tasklist': [task('new', account=account)]})
                self.assertEqual(updated['tasklist'][0]['account_name'], account)

    def test_account_rename_updates_bound_tasks_atomically(self):
        current = config()
        visible = bridge.public_state({}, current)['config']
        visible['accounts'][0]['name'] = 'renamed'
        updated = bridge.merge_patch(current, {'accounts': visible['accounts'], 'tasklist': visible['tasklist']})
        self.assertEqual([row['account_name'] for row in updated['tasklist']], ['renamed', 'renamed'])
        self.assertEqual(updated['accounts'][0]['cookie'], 'fixture-account-secret')

    def test_account_edits_allow_auto_tasks_but_reject_dangling_references(self):
        current = config()
        current['tasklist'] = [task('auto', account='auto')]
        self.assertEqual(bridge.merge_patch(current, {'accounts': []})['accounts'], [])
        with self.assertRaises(ValueError):
            bridge.merge_patch(config(), {'accounts': []})

    def test_sync_tasks_must_use_sync_manager_instead_of_config_patch(self):
        with self.assertRaises(ValueError):
            bridge.merge_patch(config(), {'sync_tasks': []})

    def test_task_validation_rejects_unknown_hosts_credentials_and_traversal(self):
        for shareurl, savepath in (
                ('http://pan.quark.cn/s/id', '/shows/demo'),
                ('https://example.invalid/s/id', '/shows/demo'),
                ('https://user:secret@pan.quark.cn/s/id', '/shows/demo'),
                ('https://pan.quark.cn/s/id', '/shows/../demo'),
                ('https://pan.quark.cn/s/id', '/shows//demo')):
            with self.subTest(shareurl=shareurl, savepath=savepath):
                row = task('unsafe')
                row.update(shareurl=shareurl, savepath=savepath)
                with self.assertRaises(ValueError):
                    bridge.merge_patch(config(), {'tasklist': [row]})

    def test_task_validation_accepts_supported_https_share_and_clean_path(self):
        row = task('safe')
        row.update(shareurl='https://pan.baidu.com/s/id', savepath='/shows/demo')
        updated = bridge.merge_patch(config(), {'tasklist': [row]})
        self.assertEqual(updated['tasklist'][0]['shareurl'], row['shareurl'])


class FakeApp:
    def __init__(self, original=None):
        self.routes = {}
        self.view_functions = {'sync_browse': original} if original else {}

    def add_url_rule(self, path, endpoint, view_func, methods):
        self.routes[path] = view_func
        self.view_functions[endpoint] = view_func


class OperationsBoundary(unittest.TestCase):
    def test_multiple_cron_rules_are_validated_and_exposed(self):
        current = config()
        current['crontab'] = '0 8 * * *\n0 20 * * *'
        scheduler = types.SimpleNamespace(state=1, _executors={}, get_jobs=lambda: [])
        result = bridge.operations_state({'scheduler': scheduler}, current)
        self.assertEqual(result['week_plan'][0]['schedule'], '0 8 * * *\n0 20 * * *')

    def test_invalid_rule_in_multiple_cron_rules_is_rejected(self):
        with self.assertRaises(ValueError):
            bridge.merge_patch(config(), {'crontab': '0 8 * * *;invalid'})

    def test_actual_scheduler_jobs_and_running_instances_are_sanitized(self):
        scheduler = types.SimpleNamespace(state=1, _executors={
            'default': types.SimpleNamespace(_lock=threading.RLock(), _instances={'C:/private/script.py': 1})})
        scheduler.get_jobs = lambda: [types.SimpleNamespace(id='C:/private/script.py', executor='default',
            next_run_time=datetime(2026, 11, 16, 9, 30, tzinfo=timezone.utc),
            args=['private-token'], kwargs={'cookie': 'private-cookie'}, name='private-path')]
        result = bridge.operations_state({'scheduler': scheduler}, config())
        self.assertEqual(result['scheduler']['status'], 'running')
        self.assertEqual(result['scheduler']['next_run_at'], '2026-11-16T09:30:00+00:00')
        self.assertTrue(result['scheduler']['running'])
        self.assertEqual(result['scheduler']['jobs'][0]['id'], 'transfer:0')
        self.assertNotIn('private', str(result))
        self.assertNotIn('fixture-', str(result))

    def test_scheduler_failure_is_unknown_despite_configured_cron(self):
        current = config()
        current['crontab'] = '* * * * *'
        scheduler = types.SimpleNamespace(state=1, get_jobs=lambda: (_ for _ in ()).throw(RuntimeError('private failure')))
        result = bridge.operations_state({'scheduler': scheduler}, current)
        self.assertEqual(result['scheduler']['status'], 'unknown')
        self.assertIsNone(result['scheduler']['next_run_at'])
        self.assertIsNone(result['scheduler']['running'])
        self.assertNotIn('private failure', str(result))

    def test_operations_route_requires_auth_before_read_and_never_saves(self):
        env = {'is_login': lambda: False, '_reload_config_data': lambda: self.fail('unauthorized read')}
        app = FakeApp()
        with patch.dict(sys.modules, {'flask': types.SimpleNamespace(jsonify=lambda **kw: kw, request=types.SimpleNamespace(method='GET'))}):
            bridge.register_routes(app, env)
        result, status = app.routes['/api/binding/admin/operations']()
        self.assertEqual(status, 401)
        env.update(is_login=lambda: True, _config_lock=threading.RLock(), _reload_config_data=lambda: config())
        result = app.routes['/api/binding/admin/operations']()
        self.assertTrue(result['success'])
        self.assertEqual(result['data']['scheduler']['status'], 'unknown')


class BrowseBoundary(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'datafiles'
        self.sibling = Path(self.temp.name) / 'datafiles-private'
        (self.root / 'shows' / 'season1').mkdir(parents=True)
        self.sibling.mkdir()
        self.calls = []
        self.request = types.SimpleNamespace(args={})
        self.authenticated = True
        self.env = {'DATAFILES_DIR': str(self.root), 'is_login': lambda: self.authenticated}
        self.app = FakeApp(lambda: self.calls.append('original') or {'success': True})
        flask = types.SimpleNamespace(jsonify=lambda **values: values, request=self.request)
        with patch.dict(sys.modules, {'flask': flask}):
            bridge.register_routes(self.app, self.env)

    def browse(self, value):
        self.request.args = {'path': value}
        return self.app.view_functions['sync_browse']()

    def test_root_nested_and_normalized_in_root_paths_reach_original(self):
        for value in ('', 'shows/season1', 'shows/../shows'):
            with self.subTest(path=value):
                self.assertEqual(self.browse(value), {'success': True})
        self.assertEqual(len(self.calls), 3)

    def test_sibling_prefix_traversal_and_absolute_paths_never_reach_original(self):
        for value in ('../datafiles-private', '..\\datafiles-private', str(self.sibling),
                      '../../', 'C:\\outside', '\\\\server\\share', '\x00'):
            with self.subTest(path=value):
                response = self.browse(value)
                self.assertIsInstance(response, tuple)
                self.assertEqual(response[1], 400)
                self.assertFalse(response[0]['success'])
        self.assertEqual(self.calls, [])

    def test_symlink_cannot_escape_datafiles(self):
        link = self.root / 'outside'
        try:
            os.symlink(self.sibling, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('Directory symlink privileges are unavailable')
        response = self.browse('outside')
        self.assertIsInstance(response, tuple)
        self.assertEqual(response[1], 400)
        self.assertEqual(self.calls, [])

    def test_resolved_link_outside_root_is_rejected_without_symlink_privileges(self):
        realpath = os.path.realpath
        # Windows runners can give TEMP an 8.3 alias. Build the fixture
        # against the canonical root used to resolve the requested directory.
        self.env['DATAFILES_DIR'] = os.path.join(str(self.root), 'shows', '..')
        link = os.path.normcase(os.path.join(realpath(self.env['DATAFILES_DIR']), 'outside'))

        def resolve(value):
            if os.path.normcase(str(value)) == link:
                return realpath(self.sibling)
            return realpath(value)

        with patch.object(bridge.os.path, 'realpath', side_effect=resolve) as lookup:
            response = self.browse('outside')
        lookup.assert_any_call(os.path.join(realpath(self.env['DATAFILES_DIR']), 'outside'))
        self.assertIsInstance(response, tuple)
        self.assertEqual(response[1], 400)
        self.assertEqual(self.calls, [])

    def test_authentication_precedes_path_inspection(self):
        self.authenticated = False
        response = self.browse('shows')
        self.assertIsInstance(response, tuple)
        self.assertEqual(response[1], 401)
        self.assertEqual(self.calls, [])


class RevisionBoundary(unittest.TestCase):
    def test_route_roundtrip_saves_only_bound_source_secret_and_rejects_replay(self):
        current = config()
        writes = []

        def save(value):
            writes.append(copy.deepcopy(value))
            current.clear()
            current.update(copy.deepcopy(value))
            return True

        env = {'is_login': lambda: True, '_config_lock': threading.Lock(),
               '_reload_config_data': lambda: current, '_save_config_to_db': save}
        request = types.SimpleNamespace(method='GET')
        app = FakeApp()
        with patch.dict(sys.modules, {'flask': types.SimpleNamespace(jsonify=lambda **kw: kw, request=request)}):
            bridge.register_routes(app, env)
            route = app.routes['/api/binding/admin/config']
            initial = route()['data']
            body = {'revision': initial['revision'],
                    'patch': {'tasklist': [initial['config']['tasklist'][1]]}}
            request.method = 'POST'
            request.get_json = lambda silent=True: body
            result = route()
            self.assertTrue(result['success'])
            self.assertEqual(len(writes), 1)
            saved = writes[0]['tasklist'][0]
            self.assertEqual(saved['taskname'], 'second')
            self.assertEqual(saved['addition']['openlist']['password'], 'fixture-second-secret')
            self.assertNotIn('_binding_ref', saved)
            self.assertNotIn('fixture-second-secret', str(result))
            self.assertNotEqual(result['data']['revision'], initial['revision'])
            self.assertEqual(route()[1], 409)
            self.assertEqual(len(writes), 1)

    def test_stale_config_rejects_save_without_mutation(self):
        current = config()
        writes = []
        env = {'is_login': lambda: True, '_config_lock': threading.Lock(),
               '_reload_config_data': lambda: current,
               '_save_config_to_db': lambda value: writes.append(value) or True}
        request = types.SimpleNamespace(method='POST', get_json=lambda silent=True: {
            'revision': 'stale', 'patch': {'tasklist': []}})
        app = FakeApp()
        with patch.dict(sys.modules, {'flask': types.SimpleNamespace(jsonify=lambda **kw: kw, request=request)}):
            bridge.register_routes(app, env)
            result = app.routes['/api/binding/admin/config']()
        self.assertEqual(result[1], 409)
        self.assertEqual(writes, [])


if __name__ == '__main__':
    unittest.main()