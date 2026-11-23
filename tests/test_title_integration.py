"""Formal-title edits stay attached to exact work identities across modules."""
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timezone
from unittest.mock import patch

from film_share.followup import task_key
from film_share.models import Drive, Folder, TransferRequest, Work
from film_share.store import Store
from film_share.web_services import WebApp
from film_share.web_store import WebStore
from tests.test_followup import FakeClient
from tests.test_resource_submission import EngineFixture


class TitleIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.app = WebApp(self.temp.name)
        self.addCleanup(self.app.deliveries.close)
        self.app.save_settings({'cas_base_url': 'http://title-integration-fixture',
                                'cas_token': 'fixture-token', 'quark_account': 'q',
                                'baidu_account': 'b'})
        self.source = {'title': '登记旧片名', 'year': 2026, 'season': 1,
                       'description': '1080p 连载中 共24集 更新至2集',
                       'quark_url': 'https://pan.quark.cn/s/old', 'quark_folder': '原名'}
        self.resource = self.app.save_resource(self.source)
        self.q = Folder(Drive.QUARK, 'q', 'q1', '原名', '/影视/原名')
        self.b = Folder(Drive.BAIDU, 'b', 'b1', '另一目录原名', '/影视/另一目录原名')
        self.similar = Folder(Drive.QUARK, 'q', 'q2', '原名特别版', '/影视/原名特别版')
        self.app.import_inventory([{'drive': str(f.drive), 'account': f.account,
                                   'folder_id': f.folder_id, 'name': f.name, 'path': f.path}
                                  for f in (self.q, self.b, self.similar)])
        with Store(self.app.core_path) as core:
            core.upsert_work(Work(self.resource['work_key'], self.resource['title'], 2026, 1))
            for folder in (self.q, self.b):
                core.confirm_link(self.resource['work_key'], folder.drive, folder.account, folder.folder_id)
            request = TransferRequest(self.resource['work_key'], Drive.QUARK, 'q',
                                      self.source['quark_url'], self.q.path)
            self.assertTrue(core.reserve_resource_submission(request, self.app.service_id(), 'watch'))
            core.update_resource_submission(request, self.app.service_id(), 'submitted', scheduled=True)
        self.client = FakeClient()
        self.app.followups.client_factory = lambda *_: self.client
        self.followup_id = self.app.followups.register({'resource_id': self.resource['id'], 'task_index': 0,
            'task_key': task_key(self.client.tasks[0]), 'series_completed': False, 'total_episodes': 24})['id']
        with WebStore(self.app.web_path) as store:
            store.db.execute("INSERT INTO groups(channel,identifier,name,enabled) VALUES ('qq','123','测试群',1)")
            store.db.commit()
            group = store.groups()[0]
        self.job = self.app.deliveries.enqueue([group], {'title': '登记旧片名',
            'text': '《登记旧片名》更新通知\n历史正文'}, 'formal-title-snapshot')[0]
        with closing(self.app.update_notifications.connect()) as db, db:
            self.batch_id = db.execute('INSERT INTO update_batches(service,work_key,title,episodes,status,text) VALUES (?,?,?,?,?,?)',
                (self.app.service_id(), self.resource['work_key'], self.job['title'], '[2]', 'queued', self.job['text'])).lastrowid
            db.execute('INSERT INTO update_batch_jobs(batch_id,job_id) VALUES (?,?)', (self.batch_id, self.job['id']))
        cache_key = self.app.catalog_shares.key(self.app.service_id(), 'quark', 'q', 'f' * 64,
                                                self.q.folder_id, self.q.path)
        self.app.catalog_shares.put(cache_key, 'quark', {'state': 'verified', 'permanent': True,
            'url': 'https://pan.quark.cn/s/owned-permanent',
            'verified_at': datetime.now(timezone.utc).isoformat()})

    def rename(self, title):
        revision = self.app.catalog_titles.metadata(self.app.service_id(), self.q)['title_revision']
        return self.app.catalog_title({'drive': 'quark', 'account': 'q', 'folder_id': 'q1',
            'path': self.q.path, 'formal_title': title, 'title_revision': revision})

    def stored_snapshots(self):
        with closing(self.app.followups.connect()) as db:
            rows = {
                'followups': [tuple(row) for row in db.execute('SELECT * FROM followups ORDER BY id')],
                'events': [tuple(row) for row in db.execute('SELECT * FROM followup_events ORDER BY id')],
                'jobs': [tuple(row) for row in db.execute('SELECT * FROM delivery_jobs ORDER BY id')],
                'batches': [tuple(row) for row in db.execute('SELECT * FROM update_batches ORDER BY id')],
                'shares': [tuple(row) for row in db.execute('SELECT * FROM catalog_share_cache ORDER BY key')],
            }
        with Store(self.app.core_path) as core:
            rows['folders'] = core.all_folders()
        return rows

    def test_catalog_title_projects_to_related_modules_and_preserves_history_and_task_bodies(self):
        before = self.stored_snapshots()
        generation = self.app.catalog_shares.generation()
        self.rename('统一正式片名')
        listing = self.app.resource_list()
        self.assertEqual(listing['items'][0]['display_title'], '统一正式片名')
        self.assertEqual(listing['items'][0]['snapshot_title'], '登记旧片名')
        self.assertEqual([row['id'] for row in self.app.resource_list('统一正式片名')['items']], [self.resource['id']])
        self.assertEqual([row['id'] for row in self.app.resource_list('登记旧片名')['items']], [self.resource['id']])
        self.assertEqual(self.app.resource_list(search='统一正式片名')['total'], 1)
        self.assertEqual(self.app.resources.get(self.resource['id'])['title'], '登记旧片名')
        current = self.app.followups.state()
        self.assertEqual(current['active'][0]['title'], '统一正式片名')
        self.assertEqual(current['active'][0]['snapshot_title'], '登记旧片名')
        self.assertEqual(current['events'][0]['current_title'], '统一正式片名')
        self.assertEqual(current['events'][0]['title'], '登记旧片名')
        notices = self.app.update_notifications.state()
        self.assertEqual(notices['works'][0]['title'], '统一正式片名')
        self.assertEqual(notices['batches'][0]['current_title'], '统一正式片名')
        self.assertEqual(notices['batches'][0]['text'], self.job['text'])
        job = self.app.delivery_list()[0]
        self.assertEqual(job['current_title'], '统一正式片名')
        self.assertEqual((job['title'], job['text'], job['fingerprint']),
                         (self.job['title'], self.job['text'], self.job['fingerprint']))
        self.assertEqual(self.app.state()['transfers'][0]['display_title'], '统一正式片名')
        self.assertEqual(before, self.stored_snapshots())
        self.assertEqual(generation, self.app.catalog_shares.generation())
        self.assertEqual(self.client.writes, [])

        with closing(self.app.followups.connect()) as db, db:
            db.execute("UPDATE followups SET status='completed' WHERE id=?", (self.followup_id,))
        archived = self.app.followups.state()['completed'][0]
        self.assertEqual((archived['title'], archived['snapshot_title']), ('统一正式片名', '登记旧片名'))

    def test_resource_title_edit_synchronizes_confirmed_directories_and_reuses_submission_identity(self):
        before = self.stored_snapshots()
        generation = self.app.catalog_shares.generation()
        updated = self.app.save_resource({**self.source, 'id': self.resource['id'], 'title': '从登记页修改的正式片名'})
        self.assertEqual(updated['work_key'], self.resource['work_key'])
        for folder in (self.q, self.b):
            self.assertEqual(self.app.catalog_titles.metadata(self.app.service_id(), folder)['formal_title'],
                             '从登记页修改的正式片名')
        self.assertEqual(self.app.catalog_titles.metadata(self.app.service_id(), self.similar)['formal_title'], self.similar.name)
        accounts = [{'drive': 'quark', 'account': 'q', 'enabled': True, 'linked': True, 'status': 'complete'},
                    {'drive': 'baidu', 'account': 'b', 'enabled': True, 'linked': True, 'status': 'complete'}]
        engine = EngineFixture()
        with patch.object(self.app.remote, 'state', return_value={'accounts': accounts}), \
             patch('film_share.web_services.CasClient', return_value=engine.client()):
            result = self.app.resource_submit({'id': updated['id']})
        self.assertEqual(result['results'][0]['status'], 'submitted')
        self.assertTrue(result['results'][0]['scheduled'])
        self.assertEqual(engine.writes, [])
        self.assertEqual(before, self.stored_snapshots())
        self.assertEqual(generation, self.app.catalog_shares.generation())
        with Store(self.app.core_path) as core:
            self.assertEqual(core.db.execute('SELECT COUNT(*) FROM resource_submissions').fetchone()[0], 1)
            self.assertEqual(core.db.execute('SELECT work_key FROM resource_submissions').fetchone()[0], self.resource['work_key'])

    def test_catalog_title_synchronizes_only_explicitly_confirmed_peer_directories(self):
        result = self.rename('共同正式片名')
        self.assertEqual({(row['drive'], row['account'], row['folder_id'], row['path'])
                          for row in result['synced_folders']},
                         {('quark', 'q', 'q1', '/影视/原名'),
                          ('baidu', 'b', 'b1', '/影视/另一目录原名')})
        self.assertEqual(self.app.catalog_titles.metadata(self.app.service_id(), self.q)['formal_title'], '共同正式片名')
        self.assertEqual(self.app.catalog_titles.metadata(self.app.service_id(), self.b)['formal_title'], '共同正式片名')
        self.assertEqual(self.app.catalog_titles.metadata(self.app.service_id(), self.similar)['formal_title'], '原名特别版')
        self.assertEqual(self.client.writes, [])

    def test_unbound_resource_cannot_take_another_work_title_or_change_its_directories(self):
        unbound = self.app.resources.save({**self.source, 'title': '原名', 'year': 2001,
                                           'quark_url': 'https://pan.quark.cn/s/unbound'})
        self.rename('绑定作品正式片名')
        self.app.save_resource({**self.source, 'id': unbound['id'], 'title': '独立作品正式片名',
                                'year': 2001, 'quark_url': 'https://pan.quark.cn/s/unbound'})
        rows = {row['id']: row for row in self.app.resource_list()['items']}
        self.assertEqual(rows[unbound['id']]['display_title'], '独立作品正式片名')
        self.assertEqual(rows[self.resource['id']]['display_title'], '绑定作品正式片名')
        self.assertNotEqual(rows[unbound['id']]['work_key'], self.resource['work_key'])
        self.assertEqual(self.app.catalog_titles.metadata(self.app.service_id(), self.q)['formal_title'], '绑定作品正式片名')
        self.assertEqual(self.app.catalog_titles.metadata(self.app.service_id(), self.b)['formal_title'], '绑定作品正式片名')
        self.assertEqual(self.client.writes, [])


if __name__ == '__main__':
    unittest.main()
