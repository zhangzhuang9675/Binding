import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from integrations import cas_followup_bridge as bridge
from tests.test_followup_bridge import Quark, environment, item
from tests.test_followup import FakeClient, files
from film_share.followup import Followups, task_key
from film_share.resources import Resources
from film_share.web_services import WebApp


class SourcePathIntegrityTests(unittest.TestCase):
    def test_candidate_url_accepts_known_cloud_folder_fragments(self):
        for fragment in ('#list/share/folder', '#/list/share/folder'):
            with self.subTest(fragment=fragment):
                url = 'https://pan.quark.cn/s/id' + fragment
                self.assertEqual(Followups._candidate_url({'quark_url': url}, 'quark'), url)
        self.assertEqual(
            Followups._candidate_url(
                {'quark_url': 'https://pan.quark.cn/s/id#javascript:alert(1)'}, 'quark'),
            '')

    def test_semantic_outer_season_folder_is_not_unwrapped(self):
        adapter = Quark({
            'root': [item('s02', 'S02', True)],
            's02': [item('e03', 'E03.mkv')],
        })
        payload, status = bridge.source_response(
            environment(adapter), 'exact', 'https://pan.quark.cn/s/id')
        self.assertEqual(status, 200)
        self.assertEqual({entry['path'] for entry in payload['data']['files']}, {'S02/E03.mkv'})

    def test_semantic_outer_extras_folder_is_not_unwrapped(self):
        adapter = Quark({
            'root': [item('extras', 'Extras', True)],
            'extras': [item('e03', 'E03.mkv')],
        })
        payload, status = bridge.source_response(
            environment(adapter), 'exact', 'https://pan.quark.cn/s/id')
        self.assertEqual(status, 200)
        self.assertEqual({entry['path'] for entry in payload['data']['files']}, {'Extras/E03.mkv'})


class FollowupEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'web.sqlite3'
        self.resources = Resources(self.path)
        self.resource = self.resources.save({
            'title': '示例剧', 'year': 2026, 'season': 1,
            'description': '1080p 连载中 共3集 更新至3集',
            'quark_url': 'https://pan.quark.cn/s/old', 'quark_folder': '原名',
        })
        self.client = FakeClient()
        self.credentials = lambda: ('http://fixture', 'fixture')
        self.core = Followups(self.path, self.credentials, self.resources,
                              client_factory=lambda *_: self.client)

    def register(self):
        return self.core.register({
            'resource_id': self.resource['id'], 'task_index': 0,
            'task_key': task_key(self.client.tasks[0]),
            'series_completed': True, 'total_episodes': 3,
        })

    def test_zero_or_missing_size_cannot_archive_on_invalid_source(self):
        row = self.register()
        for variant in ('zero', 'missing'):
            with self.subTest(variant=variant):
                self.client.writes.clear()
                entries = files(1, 2, 3)
                for entry in entries:
                    if variant == 'zero':
                        entry['size'] = 0
                    else:
                        entry.pop('size')
                self.client.snapshot['files'] = entries
                self.core.check(row['id'])
                self.assertEqual(self.client.writes, [])
                self.assertEqual(self.core.state()['active'][0]['status'], 'needs_review')
                self.assertEqual(self.core.state()['completed'], [])

    def test_configure_cannot_clear_identity_block(self):
        row = self.register()
        original_read = self.client.read_data
        self.client.read_data = lambda: {
            **original_read(),
            'accounts': [{'name': 'q', 'drive_type': 'quark', 'enabled': True, 'cookie': 'CHANGED'}],
        }
        self.core.check(row['id'])
        with self.assertRaises(ValueError):
            self.core.configure({'id': row['id'], 'series_completed': True, 'total_episodes': 3})
        self.assertEqual(self.core.state()['active'][0]['status'], 'needs_review')

    def test_explicit_rebind_updates_identity_and_exact_task_only(self):
        row = self.register()
        self.client.snapshot['files'] = files(1, 2, 3)
        self.client.sources[self.client.task['shareurl']] = {'state': 'available', 'complete': True,
                                                               'files': files(1, 2, 3)}
        self.core.check(row['id'])
        before = self.core.state()['active'][0]
        self.assertEqual(before['episodes'], [1, 2, 3])
        original_read = self.client.read_data
        self.client.read_data = lambda: {
            **original_read(),
            'accounts': [{'name': 'q', 'drive_type': 'quark', 'enabled': True, 'cookie': 'CHANGED'}],
        }
        self.core.check(row['id'])
        self.assertEqual(self.core.state()['active'][0]['status'], 'needs_review')
        result = self.core.rebind({'id': row['id'], 'task_key': task_key(self.client.tasks[0])})
        self.assertTrue(result['rebound'])
        self.assertEqual(self.core.state()['active'][0]['status'], 'active')
        self.assertEqual(self.core.state()['active'][0]['episodes'], [1, 2, 3])
        self.assertTrue(any(event['kind'] == 'identity_rebound' for event in self.core.state()['events']))
        self.core.check(row['id'])
        self.assertEqual(self.core.state()['active'][0]['status'], 'active')

    def test_rebind_rejects_task_from_a_different_drive(self):
        row = self.register()
        self.client.tasks[0]['shareurl'] = 'https://pan.baidu.com/s/wrong-drive'
        wrong_key = task_key(self.client.tasks[0])
        with self.assertRaisesRegex(ValueError, '网盘类型或来源'):
            self.core.rebind({'id': row['id'], 'task_key': wrong_key})


class DeliveryRetryAuditTests(unittest.TestCase):
    def test_cancelled_notification_retry_is_logged_as_cancelled(self):
        with tempfile.TemporaryDirectory() as temp:
            app = WebApp(temp)
            try:
                app.deliveries.retry_failed = Mock(return_value={'id': 7, 'status': 'cancelled'})
                result = app.delivery_retry({'id': 7})
                self.assertEqual(result['status'], 'cancelled')
                self.assertIn('已取消', app.state()['activity'][0]['detail'])
                self.assertNotIn('重新加入队列', app.state()['activity'][0]['detail'])
            finally:
                app.deliveries.close()
if __name__ == '__main__':
    unittest.main()
