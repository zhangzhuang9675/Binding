import hashlib
import json
import os
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timezone
from unittest.mock import patch

from film_share.cas_client import CasError
from film_share.models import Drive, Folder, Work
from film_share.store import Store
from film_share.web_services import WebApp
from film_share.web_store import WebStore
from film_share.remote_library import account_fingerprint


class WorkAssociationsApiTests(unittest.TestCase):
    def test_work_associations_projects_existing_records_without_secrets(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            app = WebApp(directory)
            self.addCleanup(app.deliveries.close)
            work_key = 'work:' + 'a' * 24
            resource = {
                'id': 7, 'work_key': work_key, 'title': '登记片名', 'year': 2026, 'season': 1,
                'baidu_url': '', 'quark_url': 'https://pan.quark.cn/s/source',
                'quark_folder': '登记片名', 'baidu_folder': '',
            }
            task = {
                'task_index': 2, 'task_key': 'current-task', 'name': '登记片名',
                'drive': 'quark', 'account': 'q', 'source_url': resource['quark_url'],
                'save_path': '/影视/登记片名',
            }
            with patch.object(app, 'service_id', return_value='service'), \
                 patch.object(app.resources, 'candidates', return_value=[resource]), \
                 patch.object(app.transfer_links, 'associations', return_value={'work_key': work_key, 'tasks': [task]}), \
                 patch.object(app.followups, 'state', return_value={'active': [{'id': 3, 'work_key': work_key, 'title': '登记片名', 'drive': 'quark', 'account': 'q', 'path': '/影视/登记片名', 'status': 'active'}], 'completed': [], 'events': []}), \
                 patch.object(app.update_notifications, 'state', return_value={'works': [], 'subscriptions': [], 'batches': []}):
                result = app.work_associations(work_key)
            self.assertEqual(result['work_key'], work_key)
            self.assertEqual(result['resources'][0]['id'], 7)
            self.assertEqual(result['tasks'][0]['task_key'], 'current-task')
            self.assertEqual(result['followups'][0]['id'], 3)
            self.assertNotIn('cookie', repr(result))
            self.assertNotIn('token', repr(result))


class ResourceTargetPathProjectionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temporary.cleanup)
        self.app = WebApp(temporary.name)
        self.addCleanup(self.app.deliveries.close)
        self.service = 'test-service'

    def link(self, resource_id, drive, path, fingerprint):
        with WebStore(self.app.web_path) as store, store.db:
            store.db.execute('''INSERT INTO transfer_task_links
                (service,fingerprint,task_key,work_key,resource_id,drive,account,share_url,save_path)
                VALUES (?,?,?,?,?,?,?,?,?)''',
                (self.service, fingerprint, 'task-' + fingerprint, 'work:test', resource_id,
                 drive, 'account', 'https://pan.example/s/' + fingerprint, path))

    def test_unique_confirmed_link_fills_empty_path(self):
        self.link(7, 'baidu', '影视/示例', 'one')
        with patch.object(self.app, 'service_id', return_value=self.service):
            rows = self.app._resource_target_path_fallback([{'id': 7, 'baidu_save_path': '', 'quark_save_path': ''}])
        self.assertEqual(rows[0]['baidu_save_path'], '/影视/示例')
        self.assertEqual(rows[0]['quark_save_path'], '')

    def test_multiple_paths_do_not_guess(self):
        self.link(7, 'baidu', '/影视/一', 'one')
        self.link(7, 'baidu', '/影视/二', 'two')
        with patch.object(self.app, 'service_id', return_value=self.service):
            rows = self.app._resource_target_path_fallback([{'id': 7, 'baidu_save_path': ''}])
        self.assertEqual(rows[0]['baidu_save_path'], '')

    def test_existing_path_is_preserved(self):
        self.link(7, 'baidu', '/影视/关联目录', 'one')
        with patch.object(self.app, 'service_id', return_value=self.service):
            rows = self.app._resource_target_path_fallback([{'id': 7, 'baidu_save_path': '/影视/登记目录'}])
        self.assertEqual(rows[0]['baidu_save_path'], '/影视/登记目录')


class WorkDetailsProjectionTests(unittest.TestCase):
    def setUp(self):
        environment = patch.dict(os.environ, {'BINDING_ENGINE_FILE': '', 'CAS_BASE_URL': '', 'CAS_TOKEN': ''})
        environment.start()
        self.addCleanup(environment.stop)
        temporary = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temporary.cleanup)
        self.app = WebApp(temporary.name)
        self.addCleanup(self.app.deliveries.close)
        with WebStore(self.app.web_path) as store:
            store.update({'cas_base_url': 'http://fixture.invalid', 'cas_token': 'private-api-sentinel'})
        self.work_key = 'work:' + 'b' * 24
        self.engine_data = {'accounts': [{'name': 'q', 'drive_type': 'quark', 'cookie': 'private-cookie-sentinel'}],
                            'tasklist': []}
        reader = patch.object(self.app, '_read_transfer_data', side_effect=lambda: self.engine_data)
        reader.start()
        self.addCleanup(reader.stop)

    def resource(self):
        return self.app.resources.save({'title': '登记片名', 'year': 2026, 'season': 2,
            'description': '连载中，更新至2集，共4集', 'corrections': {'latest_episode': 1},
            'source_page': 'https://www.swangpan.com/fixture',
            'poster_url': 'https://example.com/poster.jpg',
            'quark_url': 'https://pan.quark.cn/s/source', 'quark_folder': '来源目录'}, work_key=self.work_key)

    def task(self):
        task = {'taskname': '转存任务', 'account_name': 'q', 'savepath': '/影视/登记片名',
                'shareurl': 'https://pan.quark.cn/s/source', 'cron': '0 1 * * *',
                'addition': {'secret': 'private-task-sentinel'}}
        self.engine_data['tasklist'] = [task]
        return task

    def link(self, task, resource_id=7):
        fingerprint = self.app.transfer_links.fingerprint('quark', 'q', task['shareurl'], task['savepath'])
        with WebStore(self.app.web_path) as store, store.db:
            store.db.execute('''INSERT INTO transfer_task_links
                (service,fingerprint,account_fingerprint,task_key,work_key,resource_id,drive,account,share_url,save_path)
                VALUES (?,?,?,?,?,?,?,?,?,?)''', (self.app.service_id(), fingerprint,
                account_fingerprint(self.engine_data['accounts'][0]),
                self.app.transfer_links.task_key(task), self.work_key, resource_id,
                'quark', 'q', task['shareurl'], task['savepath']))

    def followup(self, *, baseline=None, status='active'):
        row = {'work_key': self.work_key, 'title': '追更片名', 'year': 2026, 'season': 2,
               'drive': 'quark', 'account': 'q', 'path': '/影视/登记片名',
               'series_completed': False, 'total_episodes': 4, 'episodes': [1, 3],
               'missing_episodes': [2, 4], 'baseline': baseline, 'pending': None,
               'task': {'cookie': 'private-task-sentinel'}, 'resource': {}, 'attempts': [],
               'message': '目录核对完成', 'last_checked': '2026-11-11T01:00:00Z',
               'cookie': 'private-followup-sentinel'}
        with closing(self.app.followups.connect()) as db, db:
            db.execute('INSERT INTO followups(service,account,path,work_key,status,payload) VALUES (?,?,?,?,?,?)',
                       (self.app.service_id(), 'q', row['path'], self.work_key, status, json.dumps(row)))
        return row

    def test_current_candidate_keeps_task_index_and_review_state_over_saved_summary(self):
        resource = self.resource()
        task = self.task()
        self.link(task, resource['id'])

        result = self.app.work_associations(self.work_key)

        self.assertEqual(len(result['tasks']), 1)
        self.assertEqual(result['tasks'][0].get('task_index'), 0)
        self.assertEqual(result['tasks'][0].get('name'), '转存任务')
        self.assertEqual(result['tasks'][0].get('match_reason'), 'confirmed')
        self.assertIs(result['tasks'][0].get('needs_review'), False)
        self.assertIn('confirmed_at', result['tasks'][0])
        self.assertNotIn('private-', repr(result))

    def test_registration_link_tracks_only_legacy_empty_pause_and_its_recovery(self):
        resource = self.resource()
        task = self.task()
        self.link(task, resource['id'])
        def links():
            return self.app.resource_list()['items'][0]['transfer_tasks']
        task['shareurl_ban'] = '分享为空，文件已被分享者删除'
        self.assertEqual([item['task_key'] for item in links()['tasks']], [self.app.transfer_links.task_key(task)])
        task['pattern'] = 'changed'
        self.assertEqual(links()['stale_count'], 1)

    def test_task_titles_only_return_current_exact_bindings(self):
        row = self.resource()
        task = self.task()
        self.link(task, row['id'])
        with patch.object(self.app, '_display_title', return_value=('当前正式片名', '')):
            self.assertEqual(self.app.transfer_task_titles()['titles'],
                             {self.app.transfer_links.task_key(task): '当前正式片名'})
            task['shareurl_ban'] = '分享为空，文件已被分享者删除'
            self.assertEqual(self.app.transfer_task_titles()['titles'],
                             {self.app.transfer_links.task_key(task): '当前正式片名'})
            task['savepath'] = '/other'
            self.assertEqual(self.app.transfer_task_titles()['titles'], {})

    def source_group(self):
        row = self.resource()
        main = self.task()
        backup = dict(main, shareurl='https://pan.quark.cn/s/backup')
        self.engine_data['tasklist'] = [backup, main]
        source_links = [{'drive': 'quark', 'url': t['shareurl']} for t in (main, backup)]
        self.app.resources.save({'id': row['id'], 'title': row['title'], 'year': row['year'],
                                 'season': row['season'], 'description': row['description'], 'source_links': source_links})
        for t in (main, backup):
            self.link(t, row['id'])
        return main, backup

    def test_task_titles_expose_confirmed_primary_and_backups_in_registration_order(self):
        main, backup = self.source_group()
        main['shareurl_ban'] = '分享为空，文件已被分享者删除'
        unrelated = dict(backup, shareurl='https://pan.quark.cn/s/elsewhere', savepath='/其他作品')
        self.engine_data['tasklist'].append(unrelated)
        state = self.app.transfer_task_titles()
        order = [self.app.transfer_links.task_key(t) for t in (main, backup)]
        self.assertEqual(state['source_groups'], {
            key: {'priority': rank, 'task_keys': order} for rank, key in enumerate(order, start=1)})
        self.assertEqual(set(state['titles']), set(order))
        self.assertNotIn('private-', repr(state))
        self.assertNotIn('https://', repr(state))
        self.app._read_transfer_data.assert_called_once()
        backup['pattern'] = 'changed'
        self.assertEqual(self.app.transfer_task_titles()['source_groups'], {})

    def test_partial_shared_registration_and_split_destinations_are_not_promoted(self):
        main, backup = self.source_group()
        separate = self.app.resources.save({'title': '登记片名', 'description': '连载中',
                                            'quark_url': main['shareurl']}, work_key=self.work_key)
        self.link(main, separate['id'])
        self.assertEqual(self.app.transfer_task_titles()['source_groups'], {})
        self.app.resources.delete(separate['id'])
        with WebStore(self.app.web_path) as store, store.db:
            store.db.execute('DELETE FROM transfer_task_links WHERE share_url=?', (backup['shareurl'],))
        backup['savepath'] = '/其他目录'
        self.link(backup, self.app.resources.all()[0]['id'])
        self.assertEqual(self.app.transfer_task_titles()['source_groups'], {})

    def test_registration_links_share_one_snapshot_and_preserve_each_registration(self):
        first = self.resource()
        second = self.app.resources.save({'title': first['title'], 'description': '连载中',
            'quark_url': 'https://pan.quark.cn/s/other'}, work_key=self.work_key)
        quark = self.task()
        self.link(quark, first['id'])
        self.link(quark, second['id'])
        self.engine_data['accounts'].append({'name': 'b', 'drive_type': 'baidu', 'cookie': 'private-b'})
        baidu = {**quark, 'account_name': 'b', 'shareurl': 'https://pan.baidu.com/s/sample'}
        self.engine_data['tasklist'].insert(0, baidu)
        with patch.object(self.app.transfer_links, 'task_reader', return_value=self.engine_data):
            self.app.transfer_links.confirm(first['id'], self.work_key, baidu, self.app.transfer_links.task_key(baidu))
        self.app._read_transfer_data.reset_mock()
        listing = self.app.resource_list()
        self.app._read_transfer_data.assert_called_once()
        detail = self.app.work_associations(self.work_key)
        for rows in (listing['items'], detail['resources']):
            by_id = {row['id']: row['transfer_tasks'] for row in rows}
            self.assertEqual({item['drive'] for item in by_id[first['id']]['tasks']}, {'baidu', 'quark'})
            self.assertEqual([item['drive'] for item in by_id[second['id']]['tasks']], ['quark'])
            self.assertEqual(by_id[first['id']]['stale_count'], 0)
            self.assertNotIn('private-', repr(by_id))

        self.engine_data['tasklist'].remove(baidu)
        self.engine_data['accounts'][0]['cookie'] = 'private-rotated'
        links = {row['id']: row['transfer_tasks'] for row in self.app.resource_list()['items']}
        self.assertEqual(links[first['id']], {'tasks': [], 'stale_count': 2})
        self.assertEqual(links[second['id']], {'tasks': [], 'stale_count': 1})

    def test_registration_distinguishes_no_links_from_unavailable_engine(self):
        resource = self.resource()
        self.assertEqual(self.app.resource_list()['items'][0]['transfer_tasks'], {'tasks': [], 'stale_count': 0})
        self.app._read_transfer_data.assert_not_called()
        self.link(self.task(), resource['id'])
        self.app._read_transfer_data.side_effect = CasError('private-failure')
        self.assertIsNone(self.app.resource_list()['items'][0]['transfer_tasks'])
        self.assertIsNone(self.app.work_associations(self.work_key)['resources'][0]['transfer_tasks'])

    def test_saved_task_missing_from_current_configuration_requires_review(self):
        self.resource()
        task = self.task()
        self.link(task)
        self.engine_data['tasklist'] = []

        result = self.app.work_associations(self.work_key)

        self.assertTrue(result['tasks'])
        self.assertTrue(result['tasks'][0].get('needs_review'))
        self.assertIsNone(result['tasks'][0].get('task_index'))
        self.assertEqual(result['tasks'][0].get('match_reason'), 'confirmed_stale')

    def test_edited_task_version_does_not_reuse_saved_confirmation(self):
        self.resource()
        task = self.task()
        self.link(task)
        self.engine_data['tasklist'] = [{**task, 'cron': '0 2 * * *'}]

        result = self.app.work_associations(self.work_key)

        self.assertTrue(result['tasks'])
        self.assertTrue(all(task.get('needs_review') for task in result['tasks']))
        self.assertTrue(all(task.get('match_reason') == 'confirmed_stale' for task in result['tasks']))

    def test_identity_and_resource_evidence_support_editing_without_extra_private_fields(self):
        saved = self.resource()

        result = self.app.work_associations(self.work_key)

        self.assertTrue(result.get('exists'))
        self.assertEqual(result.get('identity'), {'work_key': self.work_key, 'formal_title': '登记片名', 'season': 2})
        resource = result['resources'][0]
        for field in ('description', 'source_page', 'analysis', 'corrections', 'created_at', 'updated_at'):
            self.assertEqual(resource.get(field), saved[field])
        self.assertEqual(resource['year'], 2026)  # Existing callers retain their metadata.
        self.assertEqual(resource['poster_url'], saved['poster_url'])

    def test_deleted_registration_retains_catalog_identity_and_marks_unchecked_progress_unknown(self):
        resource = self.resource()
        self.app.resources.delete(resource['id'])
        folder = Folder(Drive.BAIDU, 'b', 'b1', '仓库原名', '/影视/仓库原名')
        with Store(self.app.core_path) as core:
            core.upsert_work(Work(self.work_key, '核心片名', 2026, 2))
            core.upsert_folder(folder)
            core.confirm_link(self.work_key, folder.drive, folder.account, folder.folder_id)
        self.app.catalog_titles.save(self.app.service_id(), folder, '当前正式片名', 0)

        result = self.app.work_associations(self.work_key)

        self.assertTrue(result.get('exists'))
        self.assertEqual(result.get('identity'), {'work_key': self.work_key, 'formal_title': '当前正式片名', 'season': 2})
        self.assertEqual(result['resources'], [])
        self.assertEqual(len(result.get('progress', [])), 1)
        self.assertIsNone(result['progress'][0]['episodes'])
        self.assertIsNone(result['progress'][0]['last_checked'])
        self.assertEqual(result['progress'][0]['status'], 'untracked')

    def test_followup_only_identity_and_last_verified_progress_do_not_expose_payload(self):
        self.followup(baseline={'file': {'fid': 'q1'}}, status='unavailable')

        result = self.app.work_associations(self.work_key)

        self.assertTrue(result.get('exists'))
        self.assertEqual(result.get('identity'), {'work_key': self.work_key, 'formal_title': '登记片名', 'season': 2})
        progress = result.get('progress', [{}])[0]
        self.assertEqual(progress.get('episodes'), [1, 3])
        self.assertEqual(progress.get('missing_episodes'), [2, 4])
        self.assertEqual(progress.get('last_checked'), '2026-11-11T01:00:00Z')
        self.assertIs(progress.get('baseline_ready'), True)
        self.assertEqual(progress.get('status'), 'unavailable')
        self.assertNotIn('private-', repr(result))

    def test_unscanned_followup_does_not_report_zero_actual_episodes(self):
        self.followup()

        result = self.app.work_associations(self.work_key)

        progress = result.get('progress', [{}])[0]
        self.assertIs(progress.get('baseline_ready'), False)
        self.assertIsNone(progress.get('episodes'))
        self.assertIsNone(progress.get('missing_episodes'))

    def test_unavailable_engine_is_a_safe_warning_and_keeps_saved_task_for_review(self):
        self.resource()
        task = self.task()
        self.link(task)
        with patch.object(self.app, '_read_transfer_data', side_effect=CasError('private-error-sentinel')):
            result = self.app.work_associations(self.work_key)

        self.assertTrue(result.get('warnings'))
        self.assertTrue(result['tasks'][0].get('needs_review'))
        self.assertNotIn('private-', repr(result))

    def test_unknown_work_has_stable_empty_schema(self):
        result = self.app.work_associations(self.work_key)

        self.assertIs(result.get('exists'), False)
        self.assertEqual(result.get('identity'), {'work_key': self.work_key, 'formal_title': '', 'season': None})
        self.assertEqual(result.get('progress'), [])
        self.assertEqual(result.get('warnings'), [])
        self.assertEqual(result['notifications'], {'subscriptions': [], 'batches': []})

    def test_work_batches_are_filtered_before_limit_and_include_delivery_times(self):
        service = self.app.service_id()
        group = {'id': 4, 'name': '测试群', 'channel': 'qq', 'identifier': '123', 'enabled': True}
        queued = self.app.deliveries.enqueue([group], {'title': '历史片名', 'text': '历史正文'})[0]
        with closing(self.app.update_notifications.connect()) as db, db:
            selected_id = db.execute('INSERT INTO update_batches(service,work_key,title,episodes,status,text) VALUES (?,?,?,?,?,?)',
                (service, self.work_key, '历史片名', '[1]', 'queued', '历史正文')).lastrowid
            db.execute('INSERT INTO update_batch_jobs(batch_id,job_id) VALUES (?,?)', (selected_id, queued['id']))
            db.executemany('INSERT INTO update_batches(service,work_key,title,episodes,status) VALUES (?,?,?,?,?)',
                [(service, 'work:' + 'c' * 24, '其他作品', '[2]', 'queued') for _ in range(105)])
            db.execute('INSERT INTO update_batches(service,work_key,title,episodes,status) VALUES (?,?,?,?,?)',
                ('other-service', self.work_key, '其他服务作品', '[3]', 'queued'))

        result = self.app.work_associations(self.work_key)

        self.assertEqual(len(result['notifications']['batches']), 1)
        batch = result['notifications']['batches'][0]
        self.assertEqual(batch['id'], selected_id)
        job = batch['jobs'][0]
        for field in ('group_id', 'created_at', 'updated_at'):
            self.assertEqual(job.get(field), queued[field])

    def test_projection_does_not_invoke_business_mutations(self):
        self.resource()
        before = self.app.deliveries.list()
        with patch.object(self.app.followups, 'check', side_effect=AssertionError('must not reconcile')), \
             patch.object(self.app.own_shares, 'ensure', side_effect=AssertionError('must not create shares')), \
             patch.object(self.app.update_notifications, 'process', side_effect=AssertionError('must not send')), \
             patch.object(self.app.resources, 'submit', side_effect=AssertionError('must not transfer')):
            self.app.work_associations(self.work_key)
        self.assertEqual(self.app.deliveries.list(), before)

    def test_saved_shares_keep_exact_directory_ownership_within_one_drive(self):
        account = self.engine_data['accounts'][0]
        fingerprint = hashlib.sha256(json.dumps(account, ensure_ascii=False, sort_keys=True,
                                                separators=(',', ':')).encode()).hexdigest()
        expected = set()
        with Store(self.app.core_path) as core:
            core.upsert_work(Work(self.work_key, '核心片名', 2026, 2))
            for index in (1, 2):
                folder = Folder(Drive.QUARK, 'q', f'q{index}', f'目录{index}', f'/影视/目录{index}')
                core.upsert_folder(folder)
                core.confirm_link(self.work_key, folder.drive, folder.account, folder.folder_id)
                url = f'https://pan.quark.cn/s/own{index}'
                key = self.app.catalog_shares.key(self.app.service_id(), 'quark', 'q', fingerprint,
                                                   folder.folder_id, folder.path)
                self.app.catalog_shares.put(key, 'quark', {'state': 'verified', 'permanent': True, 'url': url,
                    'verified_at': datetime.now(timezone.utc).isoformat()})
                expected.add(('quark', 'q', folder.path, url))

        with patch.object(self.app.own_shares, 'ensure', side_effect=AssertionError('must not create shares')):
            result = self.app.work_associations(self.work_key)

        actual = {(row['drive'], row.get('account'), row.get('path'), row['url']) for row in result['shares']}
        self.assertEqual(actual, expected)
        self.assertEqual(self.app._cached_work_links(self.work_key), {'quark': 'https://pan.quark.cn/s/own2'})

    def test_saved_shares_use_same_fingerprint_when_sync_root_is_not_root(self):
        account = {**self.engine_data['accounts'][0], 'sync_root_fid': 'q-root',
                   'sync_root_path': '/分享'}
        self.engine_data['accounts'][0] = account
        fingerprint = account_fingerprint(account)
        folder = Folder(Drive.QUARK, 'q', 'q-root-child', '目录', '/分享/目录')
        with Store(self.app.core_path) as core:
            core.upsert_work(Work(self.work_key, '核心片名', 2026, 2))
            core.upsert_folder(folder)
            core.confirm_link(self.work_key, folder.drive, folder.account, folder.folder_id)
        key = self.app.catalog_shares.key(self.app.service_id(), 'quark', 'q', fingerprint,
                                           folder.folder_id, folder.path)
        self.app.catalog_shares.put(
            key, 'quark', {'state': 'verified', 'permanent': True,
                           'url': 'https://pan.quark.cn/s/non-root',
                           'verified_at': datetime.now(timezone.utc).isoformat()})

        self.assertEqual(self.app._cached_work_links(self.work_key),
                         {'quark': 'https://pan.quark.cn/s/non-root'})


if __name__ == '__main__':
    unittest.main()
