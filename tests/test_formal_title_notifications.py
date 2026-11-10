from contextlib import closing

from film_share.update_notifications import UpdateNotifications
from film_share.web_services import WebApp
from tests.test_followup import files
from tests import test_update_notifications as fixtures
import unittest


class FormalTitleNotificationTests(unittest.TestCase):
    setUp = fixtures.UpdateNotificationTests.setUp
    configure = fixtures.UpdateNotificationTests.configure
    verify = fixtures.UpdateNotificationTests.verify

    def create(self):
        if not hasattr(self, 'app'):
            self.app = WebApp(self.tmp.name)
            self.addCleanup(self.app.deliveries.close)
            self.app.credentials = self.credentials
            self.app.import_inventory([{'drive': 'quark', 'account': 'q', 'folder_id': 'q1',
                                       'name': '原名', 'path': '/影视/原名'}])
        return UpdateNotifications(self.path, self.credentials, self.followups, self.queue,
                                   self.verify, title_resolver=self.app._notification_title)

    def rename(self, title, revision=0):
        return self.app.catalog_title({'drive': 'quark', 'account': 'q', 'folder_id': 'q1',
            'path': '/影视/原名', 'formal_title': title, 'title_revision': revision})

    def test_directory_default_and_custom_title_used_without_changing_work_identity(self):
        n = self.create()
        self.assertEqual(n.state()['works'][0]['title'], '原名')
        self.rename('正式片名')
        self.configure(n)
        n.process()
        self.client.snapshot['files'] = files(1, 2, 3)
        n.process()
        job = self.queue.list()[0]
        self.assertEqual(job['title'], '正式片名')
        self.assertIn('《正式片名》更新通知', job['text'])
        self.assertEqual(n.state()['batches'][0]['title'], '正式片名')
        self.assertEqual(n.state()['works'][0]['work_key'], self.resource['work_key'])
        self.assertEqual(self.resources.get(self.resource['id'])['title'], '示例剧')
        self.assertEqual(self.app.inventory_tree(drive='quark', account='q', parent='/影视')['folders'][0]['name'], '原名')

    def test_waiting_batch_uses_latest_title_and_history_remains_a_snapshot(self):
        n = self.create()
        self.configure(n)
        n.process()
        self.available = False
        self.client.snapshot['files'] = files(1, 2, 3)
        n.process()
        self.assertEqual(n.state()['batches'][0]['status'], 'waiting_verification')
        self.rename('首次正式片名')
        self.available = True
        n.process()
        original = self.queue.list()[0]
        self.assertEqual(original['title'], '首次正式片名')
        self.rename('后续正式片名', revision=1)
        self.client.snapshot['files'] = files(1, 2, 3, 4)
        n.process()
        jobs = self.queue.list()
        self.assertEqual(len(jobs), 2)
        self.assertEqual({j['title'] for j in jobs}, {'首次正式片名', '后续正式片名'})
        self.assertEqual(next(j for j in jobs if j['id'] == original['id'])['text'], original['text'])
        n.process()
        self.assertEqual(len(self.queue.list()), 2)

    def test_conflicting_custom_titles_preserve_pending_update_and_explain_reason(self):
        n = self.create()
        self.rename('甲片名')
        self.app.import_inventory([{'drive': 'baidu', 'account': 'b', 'folder_id': 'b1',
                                   'name': '另一个目录', 'path': '/影视/另一个目录'}])
        self.app.catalog_title({'drive': 'baidu', 'account': 'b', 'folder_id': 'b1',
            'path': '/影视/另一个目录', 'formal_title': '乙片名', 'title_revision': 0})
        with closing(n.connect()) as db, self.assertRaisesRegex(ValueError, '正式片名不一致'):
            n.title_resolver(n.service(), self.resource['work_key'], '示例剧',
                [{'drive': 'quark', 'account': 'q', 'path': '/影视/原名'},
                 {'drive': 'baidu', 'account': 'b', 'path': '/影视/另一个目录'}], db)

    def test_title_resolution_failure_is_visible_and_retries_same_episodes(self):
        n = self.create()
        self.configure(n)
        n.process()
        self.client.snapshot['files'] = files(1, 2, 3)
        good = n.title_resolver
        def conflict(*_):
            raise ValueError('同一作品的正式片名不一致，请到作品仓库修改为统一片名')
        n.title_resolver = conflict
        n.process()
        self.assertEqual(self.queue.list(), [])
        state = n.state()
        self.assertEqual(state['subscriptions'][0]['status'], 'needs_review')
        self.assertIn('正式片名不一致', state['subscriptions'][0]['message'])
        self.assertIn('正式片名不一致', state['works'][0]['title_error'])
        self.assertEqual(state['batches'][0]['episodes'], [3])
        n.title_resolver = good
        self.rename('统一片名')
        n.process()
        self.assertEqual(len(self.queue.list()), 1)
        self.assertIn('《统一片名》', self.queue.list()[0]['text'])

    def test_custom_title_wins_over_other_drive_directory_default(self):
        n = self.create()
        self.rename('统一片名')
        with closing(n.connect()) as db:
            result = n.title_resolver(n.service(), self.resource['work_key'], '登记片名',
                [{'drive': 'quark', 'account': 'q', 'path': '/影视/原名'},
                 {'drive': 'baidu', 'account': 'b', 'path': '/影视/别名'}], db)
        self.assertEqual(result, '统一片名')

    def test_metadata_lookup_uses_existing_transaction_and_exact_account_path(self):
        n = self.create()
        self.rename('独有正式片名')
        with closing(n.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            result = n.title_resolver(n.service(), self.resource['work_key'], '登记片名',
                [{'drive': 'quark', 'account': 'other', 'path': '/影视/原名'}], db)
            self.assertEqual(result, '原名')
            result = n.title_resolver(n.service(), self.resource['work_key'], '登记片名',
                [{'drive': 'quark', 'account': 'q', 'path': '/影视/原名'}], db)
            self.assertEqual(result, '独有正式片名')


if __name__ == '__main__':
    unittest.main()
