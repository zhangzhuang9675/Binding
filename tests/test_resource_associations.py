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
