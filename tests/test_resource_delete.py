"""Deleting a registration must not reuse its ID or erase execution evidence."""
from contextlib import closing
import http.client
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

from film_share.catalog import work_from_fields
from film_share.resources import Resources
from film_share.store import Store
from film_share.web_server import create_server
from film_share.web_services import WebApp
from film_share.web_store import WebStore


def candidate(**changes):
    return {'title': '删除验证作品', 'year': 2026, 'season': 1,
            'description': '连载中 共24集 更新至8集',
            'quark_url': 'https://pan.quark.cn/s/delete-fixture?pwd=1234',
            'quark_folder': '删除验证作品', **changes}


class ResourceDeleteTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.app = WebApp(self.temp.name)
        self.addCleanup(self.app.deliveries.close)
        self.saved = self.app.resources.save(candidate())

    def test_delete_hides_exact_registration_from_list_get_search_and_candidates(self):
        other = self.app.resources.save(candidate(title='另一个作品'))
        self.assertEqual(self.app.delete_resource({'id': self.saved['id']}),
                         {'deleted': True, 'id': self.saved['id']})
        self.assertEqual([row['id'] for row in self.app.resources.list()['items']], [other['id']])
        self.assertEqual(self.app.resources.list('删除验证')['total'], 0)
        self.assertEqual(self.app.resources.candidates(self.saved['work_key']), [])
        with self.assertRaisesRegex(ValueError, '不存在'):
            self.app.resources.get(self.saved['id'])
        reopened = Resources(self.app.web_path)
        self.assertEqual(reopened.list()['total'], 1)
        with self.assertRaisesRegex(ValueError, '不存在'):
            reopened.get(self.saved['id'])

    def test_deleted_id_cannot_be_reused_or_edited_and_stale_plans_cannot_submit(self):
        self.app.delete_resource({'id': self.saved['id']})
        other = self.app.resources.save(candidate(title='新登记作品'))
        self.assertGreater(other['id'], self.saved['id'])
        with self.assertRaisesRegex(ValueError, '不存在'):
            self.app.resources.save(candidate(id=self.saved['id']))
        with self.assertRaisesRegex(ValueError, '不存在'):
            self.app.resources.plan(self.saved['id'], {}, [])
        with patch('film_share.web_services.CasClient', side_effect=AssertionError('Unexpected engine call')):
            with self.assertRaisesRegex(ValueError, '不存在'):
                self.app.resource_submit({'id': self.saved['id']})
        self.assertEqual(self.app.resources.get(other['id'])['title'], '新登记作品')

    def test_delete_stops_automation_and_preserves_historical_content(self):
        work = work_from_fields(self.saved['title'], self.saved['year'], self.saved['season'])
        with Store(self.app.core_path) as store:
            store.upsert_work(work)
            with store.db:
                store.db.execute('''INSERT INTO resource_submissions
                    (service,drive,account,save_path,work_key,source_url,mode,status,scheduled)
                    VALUES (?,?,?,?,?,?,?,?,?)''',
                    ('fixture-service', 'quark', 'q', '/影视/删除验证作品', work.key,
                     candidate()['quark_url'], 'watch', 'unknown', 1))
            before_history = store.db.execute('SELECT * FROM resource_submissions').fetchall()
        snapshot = json.dumps({'resource': self.saved, 'title': self.saved['title']}, ensure_ascii=False)
        with closing(sqlite3.connect(self.app.web_path)) as db, db:
            db.execute('INSERT INTO followups(service,account,path,work_key,status,payload) VALUES (?,?,?,?,?,?)',
                       ('fixture-service', 'q', '/影视/删除验证作品', work.key, 'active', snapshot))
            db.execute('''INSERT INTO update_subscriptions(service,work_key,enabled,group_ids,urls,
                       cursor,announced,status,message) VALUES (?,?,?,?,?,?,?,?,?)''',
                       ('fixture-service', work.key, 1, '[1]', '{}', 0, '[]', 'ready', 'fixture'))
            db.execute("""INSERT INTO update_batches(service,work_key,title,episodes,status,text)
                VALUES (?,?,?,'[1]','sent','已经发送的群消息')""", ('fixture-service', work.key, self.saved['title']))
        with patch('film_share.web_services.CasClient', side_effect=AssertionError('Unexpected engine call')):
            self.app.delete_resource({'id': self.saved['id']})
        with closing(sqlite3.connect(self.app.web_path)) as db:
            self.assertEqual(db.execute('SELECT status,payload FROM followups').fetchall(), [('stopped', snapshot)])
            self.assertEqual(db.execute('SELECT enabled,status FROM update_subscriptions').fetchall(), [(0, 'disabled')])
            self.assertEqual(db.execute('SELECT status,text FROM update_batches').fetchall(), [('sent', '已经发送的群消息')])
        with Store(self.app.core_path) as store:
            self.assertEqual(store.db.execute('SELECT * FROM resource_submissions').fetchall(), before_history)
        with WebStore(self.app.web_path) as store:
            detail = store.db.execute("SELECT detail FROM activity WHERE action='resource'").fetchone()[0]
            self.assertNotIn(candidate()['quark_url'], detail)

    def test_registering_same_identity_again_restores_one_record_without_reusing_other_ids(self):
        self.app.delete_resource({'id': self.saved['id']})
        self.app.resources.save(candidate(title='其他记录'))
        restored = self.app.resources.save(candidate(description='连载中 共24集 更新至10集'))
        self.assertEqual(restored['id'], self.saved['id'])
        self.assertEqual(restored['analysis']['latest_episode'], 10)
        self.assertEqual(self.app.resources.list()['total'], 2)
        self.assertEqual(len(self.app.resources.candidates(restored['work_key'])), 1)

    def test_invalid_or_missing_delete_does_not_mutate_other_records(self):
        for payload in (None, [], {}, {'id': True}, {'id': 0}, {'id': -1}, {'id': '1'},
                        {'id': 1.0}, {'id': self.saved['id'], 'all': True}, {'id': 9999}):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                self.app.delete_resource(payload)
        self.assertEqual(self.app.resources.list()['total'], 1)
        self.app.delete_resource({'id': self.saved['id']})
        with self.assertRaisesRegex(ValueError, '不存在'):
            self.app.delete_resource({'id': self.saved['id']})

    def test_legacy_resource_database_migrates_without_losing_rows(self):
        legacy = Path(self.temp.name) / 'legacy.sqlite3'
        payload = {key: value for key, value in self.saved.items()
                   if key not in ('id', 'analysis', 'created_at', 'updated_at')}
        with closing(sqlite3.connect(legacy)) as db, db:
            db.execute('''CREATE TABLE discovered_resources(id INTEGER PRIMARY KEY,
                identity TEXT NOT NULL UNIQUE,title TEXT NOT NULL,payload TEXT NOT NULL,
                analysis TEXT NOT NULL,created_at TEXT NOT NULL DEFAULT 'fixture',
                updated_at TEXT NOT NULL DEFAULT 'fixture')''')
            db.execute('INSERT INTO discovered_resources(identity,title,payload,analysis) VALUES (?,?,?,?)',
                       ('fixture', self.saved['title'], json.dumps(payload), json.dumps(self.saved['analysis'])))
        resources = Resources(legacy)
        self.assertEqual(resources.get(1)['title'], self.saved['title'])
        resources.delete(1)
        self.assertEqual(Resources(legacy).list()['total'], 0)

    def test_http_delete_requires_login_csrf_and_exact_positive_identifier(self):
        server = create_server('127.0.0.1', 0, self.temp.name)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        cookie = csrf = ''
        def request(path, payload, override=None):
            connection = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=10)
            headers = {'Origin': f'http://127.0.0.1:{server.server_port}', 'Content-Type': 'application/json',
                       'Cookie': cookie, 'X-CSRF-Token': csrf, **(override or {})}
            connection.request('POST', path, json.dumps(payload).encode(), headers)
            response = connection.getresponse()
            result = response.status, json.loads(response.read()), response.getheader('Set-Cookie')
            connection.close()
            return result
        try:
            body = {'id': self.saved['id']}
            self.assertEqual(request('/api/resources/delete', body)[0], 401)
            status, session, header = request('/api/setup', {'password': 'delete-fixture-password'})
            self.assertEqual(status, 200)
            cookie, csrf = header.split(';')[0], session['csrf']
            self.assertEqual(request('/api/resources/delete', body, {'X-CSRF-Token': 'wrong'})[0], 403)
            self.assertEqual(self.app.resources.list()['total'], 1)
            self.assertEqual(request('/api/resources/delete', {'id': True})[0], 400)
            status, result, _ = request('/api/resources/delete', body)
            self.assertEqual((status, result), (200, {'deleted': True, 'id': self.saved['id']}))
            self.assertEqual(request('/api/resources/delete', body)[0], 400)
            self.assertEqual(self.app.resources.list()['total'], 0)
        finally:
            server.shutdown(); server.server_close(); thread.join()


if __name__ == '__main__':
    unittest.main()
