import copy
import importlib
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

from film_share.episodes import missing_pattern
from film_share.followup import task_key
from film_share.registration_run_guard import RegistrationRunUnverified, ordered_registration_tasks, registration_run_scope, _uid
from film_share.registration_sync import _scope as source_progress_scope
from film_share.remote_library import account_fingerprint
from film_share.resources import _episode_pattern
from film_share.web_services import WebApp
from film_share.web_store import WebStore


class RegistrationRunGuardTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.app = WebApp(temp.name)
        self.addCleanup(self.app.deliveries.close)
        with WebStore(self.app.web_path) as store:
            store.update({'cas_base_url': 'http://fixture.invalid', 'cas_token': 'token'})
        self.service = self.app.service_id()
        self.source = 'https://pan.quark.cn/s/fake'
        self.account = {'name': 'Q', 'drive_type': 'quark', 'enabled': True}
        self.form = {'title': '示例', 'description': '连载中', 'season': 1, 'source_links': [
            {'drive': 'quark', 'url': self.source, 'episodes': '3-4'}]}
        self.resource = self.app.resources.save(self.form)
        self.task = {'taskname': '示例', 'account_name': 'Q', 'shareurl': self.source,
                     'savepath': '/示例', 'pattern': _episode_pattern([3, 4], 1)}
        self.config = {'tasklist': [self.task], 'accounts': [self.account]}
        self.app.transfer_links.task_reader = lambda: self.config

    def confirm(self):
        self.app.transfer_links.confirm(self.resource['id'], self.resource['work_key'], self.task, task_key(self.task))

    def scope(self, task=None, config=None, live=None):
        return registration_run_scope(task or self.task, self.config if config is None else config,
                      db_path=self.app.web_path, service=self.service, read_live=live or (lambda: self.config))

    def test_confirmed_task_has_source_scoped_numbers_and_account(self):
        self.confirm()
        scope = self.scope()
        self.assertEqual(scope['episodes'], (3, 4))
        self.assertTrue(scope['managed_pattern'])
        self.assertEqual(scope['resource']['title'], '示例')
        self.assertEqual(scope['account_fingerprint'], account_fingerprint(self.account))
        self.assertEqual(scope['path'], '/示例')
        self.assertNotIn(self.source, json.dumps(scope))

    def add_backup(self, **options):
        self.form['source_links'].append({'drive': 'quark', 'url': 'https://pan.quark.cn/s/backup'})
        self.resource = self.app.resources.save({**self.form, 'id': self.resource['id']})
        backup = dict(self.task, shareurl=self.form['source_links'][1]['url'], pattern='.*', **options)
        self.config['tasklist'] = [backup, self.task]
        self.confirm()
        self.app.transfer_links.confirm(self.resource['id'], self.resource['work_key'], backup, task_key(backup))
        return backup

    def batch(self, tasks, config=None):
        return list(ordered_registration_tasks(tasks, self.config if config is None else config,
                    lambda t: bool(t.get('runweek', [1])) and t.get('enddate') != '2000-01-01',
                    db_path=self.app.web_path, service=self.service, read_live=lambda: self.config))

    def test_older_single_source_registration_can_share_the_preferred_task(self):
        backup = self.add_backup()
        older = self.app.resources.save({**self.form, 'source_links': self.form['source_links'][:1]})
        self.assertNotEqual(older['id'], self.resource['id'])
        self.app.transfer_links.confirm(older['id'], older['work_key'], self.task, task_key(self.task))
        self.assertEqual([t for t, _ in self.batch([backup, self.task])], [self.task, backup])

    def test_manual_backup_and_reversed_scheduler_order_expand_to_same_order_once(self):
        backup = self.add_backup()
        order = (task_key(self.task), task_key(backup))
        for requested in ([backup], [self.task], [backup, self.task]):
            self.assertEqual(self.batch(requested), [(self.task, order), (backup, order)])
        self.assertEqual(self.scope(backup)['source_task_order'], order)
        self.form['source_links'].reverse()
        self.app.resources.save({**self.form, 'id': self.resource['id']})
        self.assertEqual(self.scope(backup)['source_task_order'], order[::-1])
        self.assertEqual(self.batch([self.task]), [(backup, order[::-1]), (self.task, order[::-1])])

    def test_other_paused_sources_are_not_retried_on_manual_or_scheduled_runs(self):
        self.task['runweek'] = []
        backup = self.add_backup(runweek=[1])
        order = (task_key(self.task), task_key(backup))
        exported = {**self.config, 'tasklist': [backup]}
        self.assertEqual(self.batch([backup], exported), [(backup, order)])
        explicitly_retried = {k: v for k, v in self.task.items() if k != 'runweek'}
        self.assertEqual(self.batch([backup, explicitly_retried], exported),
                         [(explicitly_retried, order), (backup, order)])

    def test_clicking_an_off_weekday_source_runs_its_eligible_sibling(self):
        self.task['runweek'] = [1]
        backup = self.add_backup(runweek=[2])
        actual = list(ordered_registration_tasks([self.task], self.config, lambda task: 2 in task['runweek'],
                      db_path=self.app.web_path, service=self.service, read_live=lambda: self.config))
        self.assertEqual(actual, [(backup, (task_key(self.task), task_key(backup)))])

    def test_expired_sibling_unrelated_task_and_source_addition_after_export(self):
        backup = self.add_backup(enddate='2000-01-01')
        order = (task_key(self.task), task_key(backup))
        other = dict(self.task, savepath='/another', shareurl='https://pan.quark.cn/s/another')
        self.config['tasklist'].append(other)
        self.assertEqual(self.batch([other, self.task]), [(other, None), (self.task, order)])
        with self.subTest('new eligible source cannot be run against stale exported config'):
            backup.pop('enddate')
            self.app.transfer_links.confirm(self.resource['id'], self.resource['work_key'], backup, task_key(backup))
            self.assertEqual(self.batch([self.task], {**self.config, 'tasklist': [self.task]}), [(self.task, ())])

    def run_backup_in_engine(self, *, unavailable=False):
        vendor = Path(__file__).resolve().parents[1] / 'vendor' / 'cloud-auto-save'
        sys.path.insert(0, str(vendor))
        self.addCleanup(sys.path.remove, str(vendor))
        engine = importlib.import_module('quark_auto_save')
        from integrations import cas_incremental_transfer as transfer
        backup = self.add_backup()
        adapter = Mock(DRIVE_TYPE='quark', is_active=True, nickname='fixture')
        manager = Mock()
        manager.get_all_adapters.return_value = {'Q': adapter}
        manager.get_adapter_for_task.return_value = adapter
        adapter.save_file.side_effect = lambda ids, *args, **kwargs: {
            'code': 0, 'data': {'_sync': True, 'save_as_top_fids': ids}}
        root = {'complete': True, 'folder_id': 'directory', 'files': []}
        observed = []

        def source(_adapter, drive, url):
            primary = url == self.source
            observed.append(url)
            if primary and unavailable:
                raise ValueError('fixture source offline')
            source_id = 'main' if primary else 'backup'
            rows = []
            for number in ((3,) if primary else (3, 4)):
                name = f'示例第{number}集.{"1080p" if primary else "4K"}.mp4'
                rows.append(dict(name=name, path=name, size=500, save_fid=str(number), save_token=source_id))
            return dict(complete=True, state='available', files=rows), source_id, 'session'

        with patch.dict(os.environ, BINDING_REGISTRATION_DB=str(self.app.web_path),
                        BINDING_REGISTRATION_SERVICE=self.service), \
             patch('film_share.registration_run_guard._live_config', side_effect=lambda *a: copy.deepcopy(self.config)), \
             patch.object(engine, 'CONFIG_DATA', copy.deepcopy(self.config)), \
             patch.object(engine.Config, 'load_plugins', return_value=({}, {}, {})), \
             patch.object(engine, 'add_notify'), patch.object(sys, 'stdout', new=io.StringIO()), \
             patch.object(transfer, '_members', return_value={}), patch.object(transfer, '_owned', return_value=root), \
             patch.object(transfer, 'read_transfer_source', side_effect=source):
            engine.do_save_multi_drive(manager, [copy.deepcopy(backup)])
        self.assertEqual(observed, [self.source, backup['shareurl']])
        return [(call.args[3], call.args[0]) for call in adapter.save_file.call_args_list]

    def test_engine_manual_backup_runs_primary_then_only_new_backup_numbers_with_stale_listing(self):
        self.assertEqual(self.run_backup_in_engine(), [('main', ['3']), ('backup', ['4'])])

    def test_engine_primary_read_fails_then_backup_supplies_all_missing(self):
        self.assertEqual(self.run_backup_in_engine(unavailable=True), [('backup', ['3', '4'])])

    def test_uses_only_a_synced_total_for_the_current_registration(self):
        self.confirm()
        with closing(self.app.resources.connect()) as db, db:
            db.execute('''INSERT INTO registration_source_sync
                (resource_id,service,scope,resource_version,checked_at,next_check,observed_at,progress)
                VALUES(?,?,?,?,0,0,NULL,?)''', (self.resource['id'], self.service, source_progress_scope(self.resource),
                self.resource['updated_at'], json.dumps({'season': 1, 'total': [36, '集']})))
        self.assertEqual(self.scope()['total'], 36)
        with closing(self.app.resources.connect()) as db, db:
            db.execute("UPDATE registration_source_sync SET scope='previous-source'")
        self.assertIsNone(self.scope()['total'])

    def test_explicit_user_pattern_is_kept(self):
        self.task['pattern'] = '4K'
        self.confirm()
        self.assertFalse(self.scope()['managed_pattern'])

    def test_read_only_and_does_not_need_live_engine_for_independent_tasks(self):
        self.confirm()
        independent = dict(self.task, shareurl='https://pan.quark.cn/s/another', savepath='/another')
        unavailable = Mock(side_effect=AssertionError('independent tasks should need no HTTP lookup'))
        with patch.dict('os.environ', {}, clear=True):
            self.assertIsNone(registration_run_scope(independent, self.config))
        self.assertIsNone(self.scope(independent, live=unavailable))
        missing = Path(self.app.web_path).with_name('missing.db')
        with self.assertRaises(RegistrationRunUnverified):
            registration_run_scope(self.task, self.config, db_path=missing, service=self.service)
        self.assertFalse(missing.exists())

    def test_stale_identity_or_an_unregistered_writer_to_the_target_cannot_fall_through(self):
        self.confirm()
        altered = dict(self.task, pattern='.*')
        with self.assertRaises(RegistrationRunUnverified):
            self.scope(altered, live=lambda: {**self.config, 'tasklist': [altered]})
        with self.assertRaises(RegistrationRunUnverified):
            self.scope(config={**self.config, 'accounts': [dict(self.account, cookie='changed')]})
        for changed in (dict(self.task, shareurl='https://pan.quark.cn/s/other'), dict(self.task, account_name='another')):
            with self.assertRaises(RegistrationRunUnverified):
                self.scope(changed)
        copy_task = dict(self.task, savepath='/independent')
        with self.assertRaises(RegistrationRunUnverified):
            self.scope(copy_task)
        self.assertIsNone(self.scope(copy_task, live=lambda: {**self.config, 'tasklist': [self.task, copy_task]}))
    def test_deleted_registration_cannot_transfer_again(self):
        self.confirm()
        self.app.resources.delete(self.resource['id'])
        with self.assertRaisesRegex(RegistrationRunUnverified, '已删除'):
            self.scope()
        self.assertEqual(self.app.resources.all(), [])
        with self.assertRaises(ValueError):
            self.app.resources.get(self.resource['id'])
        with self.assertRaises(RegistrationRunUnverified):
            self.scope(live=lambda: {**self.config, 'tasklist': []})
        edited = dict(self.task, pattern='.*')
        with self.assertRaises(RegistrationRunUnverified):
            self.scope(edited, live=lambda: {**self.config, 'tasklist': [edited]})
        new_source = 'https://pan.quark.cn/s/different-work'
        other = self.app.resources.save({'title': '新作品', 'description': '连载中', 'quark_url': new_source})
        other_task = dict(self.task, taskname='新作品', shareurl=new_source, savepath='/示例/新作品')
        self.config['tasklist'].append(other_task)
        self.app.transfer_links.confirm(other['id'], other['work_key'], other_task, task_key(other_task))
        with self.assertRaises(RegistrationRunUnverified):
            self.scope()

    def test_generated_task_cannot_widen_during_save_and_link_gap_and_after_full_edit(self):
        with self.assertRaises(RegistrationRunUnverified):
            self.scope()
        self.task['task_uid'] = _uid(self.service, self.resource['work_key'], 'quark',
                                     account_fingerprint(self.account), self.source, '/示例')
        with self.assertRaises(RegistrationRunUnverified):
            self.scope()
        self.confirm()
        renamed = dict(self.task, shareurl='https://pan.quark.cn/s/different', savepath='/elsewhere')
        with self.assertRaises(RegistrationRunUnverified):
            self.scope(renamed, live=lambda: {**self.config, 'tasklist': [renamed]})

    def test_manual_paused_task_uses_live_original_and_rejects_any_other_edit(self):
        self.task.update(runweek=[], shareurl_ban='分享为空，文件已被分享者删除')
        self.confirm()
        manual = {k: v for k, v in self.task.items() if k not in ('runweek', 'shareurl_ban')}
        self.assertEqual(self.scope(manual, config={**self.config, 'tasklist': []})['episodes'], (3, 4))
        with self.assertRaises(RegistrationRunUnverified):
            self.scope(dict(manual, pattern='.*'))

    def test_managed_followup_filter_and_current_link_advance_together(self):
        self.confirm()
        original = copy.deepcopy(self.task)
        version = account_fingerprint(self.account)
        data = dict(resource=self.resource, work_key=self.resource['work_key'], account='Q', path='/示例',
                    title='示例', drive='quark', task=original, managed_pattern=False)
        self.task.update(pattern='第3期', update_subdir='(?!)')
        data['pending'] = {'action': 'replace', 'expected': original, 'target': copy.deepcopy(self.task), 'managed': True}
        with closing(self.app.resources.connect()) as db, db:
            identifier = db.execute('''INSERT INTO followups(service,account,account_fingerprint,path,work_key,status,payload)
                VALUES (?,?,?,?,?,?,?)''', (self.service, 'Q', version, '/示例', data['work_key'],
                'reconciling', json.dumps(data))).lastrowid
        self.assertTrue(self.app.followups.reconcile(self.service, identifier, data, self.config['tasklist']))
        self.assertTrue(self.scope()['managed_pattern'])

    def test_supported_start_episode(self):
        self.form['source_links'][0] = {'drive': 'quark', 'url': self.source, 'start_episode': 8}
        self.app.resources.save({**self.form, 'id': self.resource['id']})
        self.task['pattern'] = missing_pattern([], 1, 8)
        self.confirm()
        self.assertEqual(self.scope()['start_episode'], 8)
        self.assertTrue(self.scope()['managed_pattern'])

    def legacy_start_task(self, **overrides):
        self.form.update(season=4, source_links=[
            {'drive': 'quark', 'url': self.source, 'start_episode': 8}])
        self.resource = self.app.resources.save({**self.form, 'id': self.resource['id']})
        uid = _uid(self.service, self.resource['work_key'], 'quark',
                   account_fingerprint(self.account), self.source, self.task['savepath'])
        self.task.update(task_uid=uid, pattern=missing_pattern([], 1, 8), update_subdir='(?!)',
                         replace='', update_subdir_resave_mode=False)
        self.task.update(overrides)
        self.confirm()
        return self.scope()

    def test_generated_first_season_filter_after_registration_season_confirmation(self):
        from integrations.cas_incremental_transfer import _plan

        scope = self.legacy_start_task()
        self.assertTrue(scope['managed_pattern'])
        self.assertEqual(scope['resource']['season'], 4)
        self.assertEqual(scope['start_episode'], 8)
        rename = Mock()
        rename.magic_regex_conv.side_effect = lambda p, r: (p, r)
        names = ['示例第四季第7期上.mp4', '示例第四季第8期上.mp4', '示例第四季第8期下.mp4',
                 '示例第一季第9期上.mp4', '示例第10期花絮.mp4']
        source = {'complete': True, 'files': [
            dict(name=n, path=n, size=400, save_fid=str(i), save_token='fake') for i, n in enumerate(names, 1)]}
        owned = {'complete': True, 'files': [
            dict(name=names[1], path=scope['path'] + '/' + names[1], size=400)]}
        plan = _plan(self.task, scope, source, owned, rename)
        self.assertEqual([r['instalment'] for group in plan.values() for r in group],
                         [[4, '期', 8, ['下']]])

    def test_first_season_filter_on_independent_uid_is_preserved(self):
        self.assertFalse(self.legacy_start_task(task_uid='external')['managed_pattern'])

    def test_custom_subdirectory_filter_is_preserved_after_season_confirmation(self):
        self.assertFalse(self.legacy_start_task(update_subdir='4K')['managed_pattern'])

    def test_start_episode_mismatch_is_not_a_managed_filter(self):
        self.assertFalse(self.legacy_start_task(pattern=missing_pattern([], 1, 9))['managed_pattern'])

    def test_generated_filter_with_saved_episode_exclusions_is_preserved(self):
        self.assertFalse(self.legacy_start_task(pattern=missing_pattern([9], 1, 8))['managed_pattern'])
