import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from unittest.mock import patch

from film_share.cas_client import CasClient
from film_share.web_services import WebApp
from film_share.web_store import WebStore
from integrations.cas_admin_bridge import merge_patch, public_state, revision


class RegistrationTaskTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.app = WebApp(directory.name)
        self.addCleanup(self.app.deliveries.close)
        self.config = {'accounts': [{'name': 'B', 'drive_type': 'baidu'}, {'name': 'Q', 'drive_type': 'quark'}],
                       'tasklist': []}
        self.writes = 0
        self.disconnect = False
        with WebStore(self.app.web_path) as store:
            store.update({'cas_base_url': 'http://fixture.invalid', 'cas_token': 'fixture'})
        self.app.remote.discover(self.app.service_id(), self.config)
        with WebStore(self.app.web_path) as store, store.db:
            store.db.execute("UPDATE remote_accounts SET status='complete'")
        client = CasClient('http://fixture.invalid', 'fixture', self.transport)
        self.app.followups.client_factory = lambda *_: client
        mock = patch('film_share.web_services.CasClient', return_value=client)
        mock.start()
        self.addCleanup(mock.stop)
        self.payload = {'title': '正式片名', 'description': '连载中 共24集 更新至8集', 'source_links': [
            {'drive': 'baidu', 'url': 'https://pan.baidu.com/s/example-a', 'start_episode': 2},
            {'drive': 'baidu', 'url': 'https://pan.baidu.com/s/example-b', 'episodes': '3-4'},
            {'drive': 'quark', 'url': 'https://pan.quark.cn/s/example-c'}]}

    def transport(self, method, path, body):
        if path == '/data' and method == 'GET':
            data = self.config
        elif path == '/api/binding/capabilities' and method == 'GET':
            data = {'followup_management': True}
        elif path == '/api/binding/admin/config':
            if method == 'POST':
                self.assertEqual(body['revision'], revision(self.config))
                self.config = merge_patch(self.config, body['patch'])
                self.writes += 1
                if self.disconnect:
                    raise TimeoutError
            data = public_state({}, self.config)
        else:
            self.fail(f'Unexpected engine operation {method} {path}')
        return 200, json.dumps({'success': True, 'data': data}).encode()

    def test_parallel_registration_creates_and_links_all_sources_once(self):
        self.disconnect = True
        with ThreadPoolExecutor(max_workers=2) as pool:
            a, b = pool.map(self.app.save_resource, [self.payload, self.payload])
        self.assertEqual(a['id'], b['id'])
        self.assertCountEqual([set(r['status'] for r in x['registration_tasks']['items']) for x in (a,b)],
                              [{'created'}, {'existing'}])
        self.assertEqual(self.writes, 1)
        rows = self.config['tasklist']
        self.assertEqual(len({row['task_uid'] for row in rows}), 3)
        self.assertTrue(all(row['taskname'] == '正式片名' and row['savepath'] == '/影视/正式片名' for row in rows))
        self.assertNotEqual(rows[0]['pattern'], rows[1]['pattern'])
        self.assertEqual(rows[1]['update_subdir'], '(?!)')
        self.assertTrue(all('runweek' not in row for row in rows))
        links = self.app.resource_list()['items'][0]['transfer_tasks']
        self.assertEqual((len(links['tasks']), links['stale_count']), (3, 0))

    def test_saved_watch_enrolls_each_drive_and_keeps_progress_after_adding_year(self):
        payload = {**self.payload, 'season': 1,
                   'source_links': [self.payload['source_links'][0], self.payload['source_links'][2]]}
        saved = self.app.save_resource(payload)
        enrolled = saved['followups']
        self.assertEqual({row['drive'] for row in enrolled if row['registered']}, {'baidu', 'quark'}, enrolled)
        baidu_id = next(row['id'] for row in enrolled if row['drive'] == 'baidu')
        with closing(self.app.followups.connect()) as db, db:
            db.execute("""UPDATE followups SET payload=json_set(payload,'$.episodes',json('[2,3]'),
                       '$.baseline',json('[]')) WHERE id=?""", (baidu_id,))
        sibling = self.app.resources.save({**payload, 'source_links': [
            {'drive': 'baidu', 'url': 'https://pan.baidu.com/s/other'}]})
        self.assertEqual(sibling['work_key'], saved['work_key'])
        edited = self.app.save_resource({**payload, 'id': saved['id'], 'year': 2026})
        self.assertEqual(edited['work_key'], saved['work_key'])
        self.assertEqual(edited['followups'], enrolled)
        self.assertEqual(self.app.resource_track_existing({'id': saved['id']})['followups'], enrolled)
        self.assertEqual(self.writes, 1)
        active = self.app.followups.state()['active']
        self.assertEqual([(row['year'], row['resource_id']) for row in active], [(2026, saved['id'])] * 2)
        self.assertEqual(len(self.app.followups.state()['events']), 2)
        for rows in (self.app.resource_list()['items'], self.app.work_associations(saved['work_key'])['resources']):
            by_id = {item['id']: item['followups'] for item in rows}
            self.assertEqual(by_id[sibling['id']], [])
            report = next(item for item in by_id[saved['id']] if item['id'] == baidu_id)
            self.assertEqual(report, {'id': baidu_id, 'drive': 'baidu', 'status': 'active',
                                     'baseline_ready': True, 'saved_count': 2, 'total_episodes': 24})

    def test_promoting_a_source_reuses_registration_and_ranks_existing_tasks_per_drive(self):
        original, backup, quark = self.payload['source_links']
        saved = self.app.save_resource({**self.payload, 'source_links': [original, quark, backup]})
        keys = {t['shareurl']: self.app.transfer_links.task_key(t) for t in self.config['tasklist']}
        for edits in ({'id': saved['id'], 'source_links': [backup, quark, original]},
                      {'source_links': [original, quark, backup]}):
            item = self.app.save_resource({**self.payload, **edits})
            self.assertEqual(item['id'], saved['id'])
            self.assertEqual(item['baidu_url'], edits['source_links'][0]['url'])
            self.assertEqual(item['quark_url'], quark['url'])
            rows = item['registration_tasks']['items']
            self.assertEqual([(r['drive'], r['source_index'], r['source_priority'], r['status']) for r in rows],
                             [('baidu', 1, 1, 'existing'), ('baidu', 3, 2, 'existing'), ('quark', 2, 1, 'existing')])
            listing = self.app.resource_list()
            self.assertEqual(listing['total'], 1)
            links = listing['items'][0]['transfer_tasks']['tasks']
            expected = [keys[edits['source_links'][i]['url']] for i in (0, 2, 1)]
            self.assertEqual([link['task_key'] for link in links], expected)
            self.assertEqual([link['source_priority'] for link in links], [1, 2, 1])
        self.assertEqual(self.writes, 1)

    def test_repeated_source_does_not_create_a_second_task_or_priority(self):
        original, backup, quark = self.payload['source_links']
        payload = {**self.payload, 'source_links': [original, original, backup, quark]}
        saved = self.app.save_resource(payload)
        self.assertEqual(len(saved['source_links']), 3)
        self.assertEqual(len(self.config['tasklist']), 3)
        with self.assertRaisesRegex(ValueError, '不同的集数筛选'):
            self.app.save_resource({**payload, 'id': saved['id'], 'source_links': [original, {**original, 'start_episode': 4}]})
        self.assertEqual(self.writes, 1)

    def test_legacy_single_link_defaults_to_primary(self):
        from film_share.resources import ordered_drive_sources
        url = self.payload['source_links'][0]['url']
        resource = {'baidu_url': url, 'baidu_episodes': '2,3'}
        self.assertEqual(ordered_drive_sources(resource, 'baidu'), [
            {'drive': 'baidu', 'url': url, 'episodes': '2,3', '_order': 1, 'source_priority': 1}])
        self.assertEqual(ordered_drive_sources(resource, 'quark'), [])

    def test_adopt_existing_requires_confirmed_current_scheduled_task_without_external_write(self):
        source = self.payload['source_links'][2]
        payload = {**self.payload, 'season': 1, 'source_links': [source], 'quark_save_path': '/我的目录'}
        resource = self.app.resources.save(payload)
        task = {'account_name': 'Q', 'shareurl': source['url'], 'savepath': '/我的目录', 'runweek': []}
        self.config['tasklist'] = [task]
        def enroll():
            return self.app.resource_track_existing({'id': resource['id']})['followups'][0]
        def confirm():
            self.app.transfer_links.confirm(resource['id'], resource['work_key'], task,
                                            self.app.transfer_links.task_key(task))
        self.assertFalse(enroll()['registered'])
        confirm()
        self.assertIn('暂停', enroll()['reason'])
        task['runweek'] = [1]
        self.assertFalse(enroll()['registered'])
        confirm()
        self.config['accounts'][1]['cookie'] = 'other-account'
        self.assertFalse(enroll()['registered'])
        del self.config['accounts'][1]['cookie']
        enrolled = enroll()
        self.assertTrue(enrolled['registered'], enrolled)
        self.assertEqual(enroll(), enrolled)
        self.assertEqual(self.writes, 0)

    def test_filling_season_adopts_original_tasks_and_corrected_total_preserves_manual_override(self):
        payload = {**self.payload, 'source_links': [self.payload['source_links'][0], self.payload['source_links'][2]]}
        original = self.app.save_resource(payload)
        self.assertFalse(any(r['registered'] for r in original['followups']))
        saved = self.app.save_resource({**payload, 'id': original['id'], 'season': 1})
        self.assertEqual(saved['work_key'], original['work_key'])
        ids = {r['drive']: r['id'] for r in saved['followups'] if r['registered']}
        self.assertEqual(set(ids), {'baidu', 'quark'})
        self.app.followups.configure({'id': ids['baidu'], 'series_completed': False, 'total_episodes': 30})
        self.app.save_resource({**payload, 'id': original['id'], 'season': 1, 'corrections': {'total_episodes': 28}})
        tracked = {r['drive']: r for r in self.app.followups.state()['active']}
        self.assertEqual(tracked['baidu']['total_episodes'], 30)
        self.assertEqual(tracked['quark']['total_episodes'], 28)
        self.assertEqual(tracked['quark']['missing_episodes'], list(range(1,29)))
        self.assertEqual(self.writes, 1)

    def test_registered_sources_share_one_destination_check_without_replacing_each_other(self):
        from tests.test_followup import FakeClient
        saved = self.app.save_resource({**self.payload, 'season': 1})
        reports = saved['followups']
        self.assertTrue(all(r['registered'] for r in reports), reports)
        self.assertEqual({r['drive'] for r in reports}, {'baidu', 'quark'})
        identifier, = {r['id'] for r in reports if r['drive'] == 'baidu'}
        client = FakeClient()
        client.read_data = lambda: self.config
        client.snapshot.update(account_name='B', drive_type='baidu')
        self.app.followups.client_factory = lambda *_: client
        self.assertTrue(self.app.followups.check(identifier)['target_checked'])
        self.assertFalse(client.writes)
        self.config['tasklist'].append({**self.config['tasklist'][0], 'shareurl': 'https://pan.baidu.com/s/other'})
        self.app.followups.check(identifier)
        state = next(r for r in self.app.followups.state()['active'] if r['id'] == identifier)
        self.assertEqual(state['status'], 'needs_review')
        self.assertFalse(client.writes)

    def test_adopt_one_confirmed_task_and_measure_progress_without_year_or_archive(self):
        from tests.test_followup import FakeClient
        sources = [self.payload['source_links'][1], self.payload['source_links'][2]]
        resource = self.app.resources.save({**self.payload, 'season': 1, 'source_links': sources})
        for name, source in zip(('B', 'Q'), sources):
            task = {'account_name': name, 'shareurl': source['url'], 'savepath': '/我的作品'}
            self.config['tasklist'].append(task)
            self.app.transfer_links.confirm(resource['id'], resource['work_key'], task,
                                            self.app.transfer_links.task_key(task))
        selected = {'id': resource['id'], 'task_index': 1, 'task_key': self.app.transfer_links.task_key(task),
                    'total_episodes': 2, 'series_completed': True}
        with self.assertRaisesRegex(ValueError, '已变化'):
            self.app.resource_track_existing({**selected, 'task_index': 0})
        reports = self.app.resource_track_existing(selected)['followups']
        self.assertEqual([r['drive'] for r in reports if r['registered']], ['quark'])
        client = FakeClient()
        client.read_data = lambda: self.config
        client.snapshot.update(account_name='Q', drive_type='quark')
        client.sources[task['shareurl']] = {'state': 'invalid', 'files': []}
        self.app.followups.client_factory = lambda *_: client
        self.app.followups.check(reports[0]['id'])
        state = self.app.followups.state()
        self.assertEqual(len(state['active']), 1)
        self.assertEqual((state['active'][0]['episodes'], state['active'][0]['status']), ([1,2], 'needs_review'))
        self.assertTrue(state['active'][0]['series_completed'])
        self.assertIn('年份', state['active'][0]['message'])
        self.assertFalse(client.writes)

    def test_registration_keeps_checking_for_missing_content_until_removed(self):
        self.payload['description'] = '暂无更新说明'
        first = self.app.save_resource(self.payload)
        self.assertTrue(all('runweek' not in row for row in self.config['tasklist']))
        again = self.app.save_resource({**self.payload, 'id': first['id'], 'description': '全24集'})
        self.assertEqual([i['status'] for i in again['registration_tasks']['items']], ['existing'] * 3)
        self.assertEqual(self.writes, 1)
        self.assertTrue(all('runweek' not in row for row in self.config['tasklist']))

    def test_lost_second_link_is_repaired_by_resaving_the_same_registration(self):
        saved = self.app.save_resource(self.payload)
        with WebStore(self.app.web_path) as store, store.db:
            store.db.execute('DELETE FROM transfer_task_links WHERE resource_id=? AND share_url=?',
                             (saved['id'], self.payload['source_links'][1]['url']))
        again = self.app.save_resource({**self.payload, 'id': saved['id']})
        self.assertEqual([r['status'] for r in again['registration_tasks']['items']], ['existing'] * 3)
        self.assertEqual(len(self.app.resource_list()['items'][0]['transfer_tasks']['tasks']), 3)
        self.assertEqual(self.writes, 1)

    def test_one_unavailable_account_does_not_block_other_drive_or_replace_deleted_tasks(self):
        self.config['accounts'][1]['cookie'] = 'new-fixture-login'
        saved = self.app.save_resource(self.payload)
        self.assertCountEqual([i['status'] for i in saved['registration_tasks']['items']], ['created','created','review'])
        self.config['tasklist'].pop()
        again = self.app.save_resource({**self.payload, 'id': saved['id']})
        self.assertCountEqual([i['status'] for i in again['registration_tasks']['items']], ['existing','review','review'])
        self.assertEqual(self.writes, 1)
