import json
import tempfile
import unittest
from contextlib import closing
from unittest.mock import patch

from film_share.resources import Resources


def resource_payload(**changes):
    return {
        'title': '关联作品', 'year': 2026, 'season': 1,
        'source_page': 'https://www.swangpan.com/resource/example',
        'description': '连载中 共24集 更新至8集',
        'baidu_url': '', 'quark_url': 'https://pan.quark.cn/s/example',
        'baidu_folder': '', 'quark_folder': '关联作品', **changes,
    }


class ResourceAssociationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.resources = Resources(self.temp.name + '/web.sqlite3')

    def test_plan_reports_existing_linked_task_without_creating_duplicate_draft(self):
        saved = self.resources.save(resource_payload())
        result = self.resources.plan(
            saved['id'],
            {'quark_account': 'q', 'quark_save_path': '/影视'},
            [{'drive': 'quark', 'account': 'q', 'enabled': True, 'linked': True}],
            linked_tasks=[{'drive': 'quark', 'account': 'q', 'path': '/影视/关联作品',
                           'task_key': 'current-task', 'name': '关联任务'}],
        )
        self.assertEqual(result['tasks'], [])
        self.assertEqual(result['existing'][0]['task_key'], 'current-task')
        self.assertEqual(result['existing'][0]['drive'], 'quark')

    def test_plan_without_linked_tasks_preserves_existing_draft_shape(self):
        saved = self.resources.save(resource_payload())
        result = self.resources.plan(
            saved['id'],
            {'quark_account': 'q', 'quark_save_path': '/影视'},
            [{'drive': 'quark', 'account': 'q', 'enabled': True, 'linked': True}],
        )
        self.assertEqual(len(result['tasks']), 1)
        self.assertEqual(result['existing'], [])

    def test_plan_keeps_same_drive_sources_and_filters_saved_episodes(self):
        saved = self.resources.save(resource_payload(
            quark_url='',
            baidu_url='https://pan.baidu.com/s/first',
            source_links=[
                {'drive': 'baidu', 'url': 'https://pan.baidu.com/s/first', 'episodes': '1-3'},
                {'drive': 'baidu', 'url': 'https://pan.baidu.com/s/second', 'episodes': '4-6'},
            ],
            baidu_save_path='/影视/关联作品',
        ))
        result = self.resources.plan(
            saved['id'],
            {'baidu_account': 'b', 'baidu_save_path': '/影视'},
            [{'drive': 'baidu', 'account': 'b', 'enabled': True, 'linked': True}],
            saved_episodes={('baidu', 'b', '/影视/关联作品'): {1, 4}},
        )
        self.assertEqual([task['source_order'] for task in result['tasks']], [1, 2])
        self.assertEqual([task['requested_episodes'] for task in result['tasks']], [[2, 3], [5, 6]])
        self.assertEqual([task['skipped_episodes'] for task in result['tasks']], [[1], [4]])
        self.assertTrue(all(task['payload']['savepath'] == '/影视/关联作品' for task in result['tasks']))

    def test_submit_reuses_one_linked_drive_and_submits_other_drive(self):
        from film_share.store import Store
        from tests.test_resource_submission import EngineFixture

        saved = self.resources.save(resource_payload(
            description='全24集', baidu_url='https://pan.baidu.com/s/example', baidu_folder='百度作品'))
        engine = EngineFixture()
        accounts = [
            {'drive': 'quark', 'account': 'q', 'enabled': True, 'linked': True},
            {'drive': 'baidu', 'account': 'b', 'enabled': True, 'linked': True},
        ]
        settings = {'quark_account': 'q', 'quark_save_path': '/影视',
                    'baidu_account': 'b', 'baidu_save_path': '/影视'}
        with Store(self.temp.name + '/core.sqlite3') as core:
            result = self.resources.submit(
                saved['id'], settings, accounts, core, engine.client(),
                service='fictional-service',
                linked_tasks=[{'drive': 'quark', 'account': 'q',
                               'task_key': 'existing-quark',
                               'save_path': '/影视/关联作品'}])
        statuses = {item['drive']: item['status'] for item in result['results']}
        self.assertEqual(statuses['quark'], 'existing')
        self.assertEqual(statuses['baidu'], 'submitted')
        self.assertEqual([path for path, _ in engine.writes], ['/run_script_now'])


class ResourceSubmissionAssociationTests(unittest.TestCase):
    def setUp(self):
        from film_share.web_services import WebApp
        from film_share.web_store import WebStore
        from tests.test_resource_submission import EngineFixture

        self.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.temp.cleanup)
        self.app = WebApp(self.temp.name)
        self.addCleanup(self.app.deliveries.close)
        self.engine = EngineFixture()
        with WebStore(self.app.web_path) as store:
            store.update({'cas_base_url': 'https://fictional-engine.example',
                          'cas_token': 'fictional-token', 'quark_account': 'q',
                          'baidu_account': 'b'})
        self.app.remote.discover(self.app.service_id(), {'accounts': self.engine.accounts, 'tasklist': []})
        with WebStore(self.app.web_path) as store, store.db:
            store.db.execute("UPDATE remote_accounts SET status='complete',accessible=1")
        self.saved = self.app.resources.save(resource_payload(
            description='全24集', baidu_url='https://pan.baidu.com/s/example', baidu_folder='百度作品'))
        task = {'taskname': '已有夸克', 'account_name': 'q',
                'shareurl': self.saved['quark_url'], 'savepath': '/影视/关联作品'}
        self.engine.tasks = [task]

    def test_web_submit_preserves_linked_task_and_executes_only_missing_drive(self):
        with patch('film_share.web_services.CasClient', side_effect=lambda *_: self.engine.client()):
            task = self.engine.tasks[0]
            self.app.transfer_links.confirm(self.saved['id'], self.saved['work_key'], task,
                                            self.app.transfer_links.task_key(task))
            result = self.app.resource_submit({'id': self.saved['id']})
            again = self.app.resource_submit({'id': self.saved['id']})
        self.assertEqual({item['drive']: item['status'] for item in result['results']},
                         {'quark': 'existing', 'baidu': 'submitted'})
        self.assertTrue(result['submitted'])
        self.assertEqual([path for path, _ in self.engine.writes], ['/run_script_now'])
        self.assertEqual(self.engine.writes[0][1]['tasklist'][0]['account_name'], 'b')
        self.assertEqual(len(self.engine.tasks), 1)
        self.assertEqual({item['drive']: item['status'] for item in again['results']},
                         {'quark': 'existing', 'baidu': 'submitted'})

    def test_partial_submission_repair_relinks_task_without_external_write(self):
        self.engine.tasks = []
        resource = self.app.resources.save(resource_payload(
            year=None, season=None, description='连载中 共24集 更新至8集'))
        with patch('film_share.web_services.CasClient', side_effect=lambda *_: self.engine.client()), \
             patch.object(self.app, '_link_submitted_tasks', side_effect=RuntimeError('simulated interruption')):
            result = self.app.resource_submit({'id': resource['id']})
        self.assertEqual(result['results'][0]['status'], 'submitted')
        repairs = self.app.integration_repairs(resource['work_key'])
        self.assertEqual(len(repairs), 1)
        self.assertEqual(repairs[0]['status'], 'pending_links')
        self.assertNotIn('payload', repairs[0])
        writes = list(self.engine.writes)

        with patch('film_share.web_services.CasClient', side_effect=lambda *_: self.engine.client()):
            self.app.repair_integrations(self.app.service_id(), resource['work_key'])

        links = self.app.transfer_links.associations(resource['work_key'])['tasks']
        self.assertEqual(len(links), 1)
        self.assertEqual(links[0]['account'], 'q')
        self.assertEqual(self.app.integration_repairs(resource['work_key']), [])
        self.assertEqual(self.engine.writes, writes)

    def test_repair_without_core_submission_stays_pending_and_never_retries_engine(self):
        resource = self.app.resources.save(resource_payload())
        repair_id = self.app._queue_integration_repair(
            'resource_submit', self.app.service_id(), resource['id'], resource['work_key'],
            {'mode': 'once', 'expected_drives': ['quark']})
        self.app.repair_integrations(self.app.service_id(), resource['work_key'])

        repairs = self.app.integration_repairs(resource['work_key'])
        self.assertEqual(repairs[0]['id'], repair_id)
        self.assertEqual(repairs[0]['status'], 'pending_core')
        self.assertIn('未自动重试', repairs[0]['last_error'])
        self.assertEqual(self.engine.writes, [])

    def save_with_candidates(self, candidates):
        with patch('film_share.web_services.CasClient', side_effect=lambda *_: self.engine.client()), \
             patch.object(self.app, '_work_task_candidates', return_value=candidates):
            return self.app.save_resource({**resource_payload(
                description='全24集', baidu_url=self.saved['baidu_url'], baidu_folder='百度作品'),
                'id': self.saved['id']})

    def add_baidu_task(self):
        self.engine.tasks.append({'taskname': '已有百度', 'account_name': 'b',
                                  'shareurl': self.saved['baidu_url'], 'savepath': '/影视/百度作品'})
        return [dict(self.app.transfer_links._task_summary(task, index,
                     {a['name']: a for a in self.engine.accounts}), needs_review=False)
                for index, task in enumerate(self.engine.tasks)]

    def test_save_confirms_unique_trusted_task_for_each_drive(self):
        candidates = self.add_baidu_task()
        self.save_with_candidates(candidates)
        links = self.app.transfer_links.associations(self.saved['work_key'])['tasks']
        self.assertEqual({item['drive'] for item in links}, {'baidu', 'quark'})
        self.assertEqual(self.engine.writes, [])

    def test_save_does_not_confirm_ambiguous_drive(self):
        candidates = self.add_baidu_task()
        candidates[0]['needs_review'] = True
        self.save_with_candidates(candidates)
        links = self.app.transfer_links.associations(self.saved['work_key'])['tasks']
        self.assertEqual([item['drive'] for item in links], ['baidu'])

    def test_save_does_not_confirm_task_changed_since_candidate_snapshot(self):
        candidates = self.add_baidu_task()
        self.engine.tasks[0]['pattern'] = 'changed-after-snapshot'
        self.save_with_candidates(candidates)
        links = self.app.transfer_links.associations(self.saved['work_key'])['tasks']
        self.assertEqual([item['drive'] for item in links], ['baidu'])

    def test_reused_task_is_not_reconfirmed_after_engine_version_changes(self):
        with patch('film_share.web_services.CasClient', side_effect=lambda *_: self.engine.client()):
            task = self.engine.tasks[0]
            key = self.app.transfer_links.task_key(task)
            self.app.transfer_links.confirm(self.saved['id'], self.saved['work_key'], task, key)
            task['pattern'] = 'new-rules-after-candidate-check'
            self.app._link_submitted_tasks(self.saved, {'results': [
                {'drive': 'quark', 'account': 'q', 'path': task['savepath'],
                 'status': 'existing', 'scheduled': False}]})
        links = self.app.transfer_links.associations(self.saved['work_key'])['tasks']
        self.assertEqual([item['task_key'] for item in links], [key])


class RegistrationPrefillAssociationTests(unittest.TestCase):
    def test_prefill_exposes_association_projection_while_preserving_existing_fields(self):
        from film_share.resource_catalog import registration_prefill

        class Links:
            def candidates(self, work_key, resource, **kwargs):
                return [{'task_index': 0, 'task_key': 'task-key', 'name': '任务',
                         'drive': 'quark', 'account': 'q', 'source_url': resource['quark_url'],
                         'save_path': '/影视/关联作品', 'match_reason': 'exact source and path',
                         'needs_review': False}]

        class App:
            transfer_links = Links()

        app = App()
        # The behavior contract is exercised with a minimal snapshot supplied by
        # the application adapter; the implementation must retain legacy fields.
        app.remote = type('Remote', (), {'lock': __import__('threading').RLock(),
                                         'state': lambda self, service: {'accounts': []}})()
        app.catalog_shares = type('Shares', (), {'generation': lambda self: 1})()
        app.service_id = lambda: 'service'
        app.resources = type('Resources', (), {'connect': lambda self: __import__('sqlite3').connect(':memory:')})()
        groups = {'关联作品': {'records': [{'id': 1, 'work_key': 'work:' + 'a' * 24,
                                             'title': '关联作品', 'quark_url': 'https://pan.quark.cn/s/example'}],
                              'folders': []}}
        with patch('film_share.resource_catalog._snapshot', side_effect=[('service', groups), ('service', groups)]):
            result = registration_prefill(app, '关联作品')
        self.assertIn('records', result)
        self.assertIn('folders', result)
        self.assertEqual(result['work_key'], 'work:' + 'a' * 24)
        self.assertEqual(result['associations'][0]['task_key'], 'task-key')

    def test_prefill_keeps_ambiguous_candidates_for_explicit_selection(self):
        from film_share.resource_catalog import registration_prefill

        class Links:
            task_reader = None

            def candidates(self, work_key, resource, **kwargs):
                return [
                    {'task_index': 0, 'task_key': 'one', 'drive': 'quark',
                     'account': 'q', 'source_url': resource['quark_url'],
                     'save_path': '/影视/一', 'needs_review': True},
                    {'task_index': 1, 'task_key': 'two', 'drive': 'quark',
                     'account': 'q', 'source_url': resource['quark_url'],
                     'save_path': '/影视/二', 'needs_review': True},
                ]

        class App:
            transfer_links = Links()

        app = App()
        app.remote = type('Remote', (), {'lock': __import__('threading').RLock(),
                                         'state': lambda self, service: {'accounts': []}})()
        app.catalog_shares = type('Shares', (), {'generation': lambda self: 1})()
        app.service_id = lambda: 'service'
        app.resources = type('Resources', (), {'connect': lambda self: __import__('sqlite3').connect(':memory:')})()
        groups = {'关联作品': {'records': [{'id': 1, 'work_key': 'work:' + 'a' * 24,
                                             'title': '关联作品', 'quark_url': 'https://pan.quark.cn/s/example'}],
                              'folders': []}}
        from unittest.mock import patch
        with patch('film_share.resource_catalog._snapshot', side_effect=[('service', groups), ('service', groups)]):
            result = registration_prefill(app, '关联作品')
        self.assertEqual([item['task_key'] for item in result['source_candidates']], ['one', 'two'])
        self.assertTrue(all(item['needs_review'] for item in result['associations']))


if __name__ == '__main__':
    unittest.main()
