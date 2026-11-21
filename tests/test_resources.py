import http.client
import hashlib
import json
import tempfile
import threading
import unittest
from contextlib import closing

from film_share.web_services import WebApp
from film_share.web_server import create_server


def candidate(**changes):
    return {'title': '示例剧', 'year': 2026, 'season': 1,
            'source_page': 'https://www.swangpan.com/resource/example',
            'description': '连载中 共24集 更新至8集',
            'baidu_url': '', 'quark_url': 'https://pan.quark.cn/s/example?pwd=1234',
            'baidu_folder': '', 'quark_folder': '示-例-据（持续更新）', **changes}


class ResourceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.app = self.new_app()

    def new_app(self):
        app = WebApp(self.temp.name)
        self.addCleanup(app.deliveries.close)
        return app

    def test_save_persists_evidence_and_deduplicates_repeated_discovery(self):
        saved = self.app.resources.save(candidate())
        again = self.app.resources.save(candidate(description='连载中 共24集 更新至10集'))
        self.assertEqual(saved['id'], again['id'])
        reopened = self.new_app().resources.list()
        self.assertEqual(reopened['total'], 1)
        row = reopened['items'][0]
        self.assertEqual(row['analysis']['latest_episode'], 10)
        self.assertEqual(row['source_page'], candidate()['source_page'])
        self.assertEqual(row['description'], '连载中 共24集 更新至10集')
        self.assertFalse(row['analysis']['completion_verified'])
        self.assertTrue(row['updated_at'])
        self.assertNotIn(candidate()['quark_url'], str(self.app.state()['activity']))

    def test_identity_and_corrections_are_preserved_on_edit(self):
        first = self.app.resources.save(candidate())
        self.app.resources.save(candidate(year=2025))
        self.app.resources.save(candidate(season=2))
        edited = self.app.resources.save({**candidate(), 'id': first['id'], 'corrections': {'latest_episode': 24, 'series_status': 'completed'}})
        self.assertEqual(edited['analysis']['recommendation'], 'once')
        self.assertEqual(self.app.resources.list()['total'], 3)
        self.assertEqual(edited['description'], candidate()['description'])
        self.assertTrue(edited['analysis']['corrected'])

    def test_same_year_and_season_title_edit_keeps_work_key_and_source_change_rekeys_identity(self):
        saved = self.app.resources.save(candidate())
        original_key = saved['work_key']
        with closing(self.app.resources.connect()) as db:
            original_identity = db.execute('SELECT identity FROM discovered_resources WHERE id=?', (saved['id'],)).fetchone()[0]
        renamed = self.app.resources.save({**candidate(title='正式片名'), 'id': saved['id']})
        self.assertEqual(renamed['work_key'], original_key)
        with closing(self.app.resources.connect()) as db:
            self.assertEqual(db.execute('SELECT identity FROM discovered_resources WHERE id=?',
                                        (saved['id'],)).fetchone()[0], original_identity)
        changed_url = 'https://pan.quark.cn/s/replacement?pwd=5678'
        edited = self.app.resources.save({**candidate(title='正式片名', quark_url=changed_url), 'id': saved['id']})

        self.assertEqual(edited['work_key'], original_key)
        self.assertEqual([row['id'] for row in self.app.resources.candidates(original_key)], [saved['id']])
        with closing(self.app.resources.connect()) as db:
            identity = db.execute('SELECT identity FROM discovered_resources WHERE id=?', (saved['id'],)).fetchone()[0]
        expected = hashlib.sha256(json.dumps([original_key, '', changed_url], ensure_ascii=False).encode()).hexdigest()
        self.assertEqual(identity, expected)

    def test_year_or_season_edit_starts_a_new_work_key(self):
        saved = self.app.resources.save(candidate())
        edited = self.app.resources.save({**candidate(year=2025), 'id': saved['id']})
        self.assertNotEqual(edited['work_key'], saved['work_key'])

    def test_internal_work_key_and_connection_can_join_an_application_transaction(self):
        saved = self.app.resources.save(candidate())
        with closing(self.app.resources.connect()) as db:
            edited = self.app.resources.save({**candidate(title='仓库正式片名'), 'id': saved['id']},
                                              work_key=saved['work_key'], db=db)
            self.assertEqual(edited['work_key'], saved['work_key'])
            self.assertTrue(db.in_transaction)
            stored = db.execute('SELECT json_extract(payload, "$.work_key") FROM discovered_resources WHERE id=?',
                                (saved['id'],)).fetchone()[0]
            self.assertEqual(stored, saved['work_key'])
            db.rollback()
        self.assertEqual(self.app.resources.get(saved['id'])['title'], saved['title'])
        with self.assertRaises(ValueError):
            self.app.resources.save(candidate(), work_key='work:user-selected')
        with self.assertRaises(ValueError):
            self.app.resources.save(candidate(work_key=saved['work_key']))

    def test_renamed_resource_reuses_existing_submission_and_confirmed_mapping(self):
        from film_share.models import Drive, Folder
        from film_share.store import Store
        from tests.test_resource_submission import EngineFixture

        saved = self.app.resources.save(candidate())
        settings = {'quark_account': 'q', 'quark_save_path': '/影视'}
        accounts = [{'drive': 'quark', 'account': 'q', 'enabled': True, 'linked': True}]
        engine = EngineFixture()
        with Store(self.app.core_path) as core:
            first = self.app.resources.submit(saved['id'], settings, accounts, core,
                                              engine.client(), service='fictional-service')
            self.assertEqual(first['results'][0]['status'], 'submitted')
            self.assertEqual(len(engine.writes), 2)
            renamed = self.app.resources.save({**candidate(title='修改后的正式片名'), 'id': saved['id']})
            second = self.app.resources.submit(renamed['id'], settings, accounts, core,
                                               engine.client(), service='fictional-service')
            self.assertEqual(second['results'][0]['status'], 'submitted')
            self.assertEqual(len(engine.writes), 2)
            self.assertEqual(core.db.execute('SELECT key FROM works').fetchall(), [(saved['work_key'],)])

            folder = Folder(Drive.QUARK, 'q', 'confirmed-folder', '旧目录名', '/原有目录/旧目录名')
            core.upsert_folder(folder)
            core.confirm_link(saved['work_key'], Drive.QUARK, 'q', folder.folder_id)
            # Once-mode reuse must follow the preserved key's confirmed folder,
            # even though its directory and current display title differ.
            self.app.resources.save({**candidate(title='修改后的正式片名', description='全24集'), 'id': saved['id']})
            existing = self.app.resources.submit(saved['id'], settings, accounts, core,
                                                 engine.client(), service='fictional-service')
            self.assertEqual(existing['results'][0]['status'], 'existing')
            self.assertEqual(len(engine.writes), 2)

    def test_poster_is_optional_https_metadata_and_is_never_downloaded(self):
        saved = self.app.resources.save(candidate(poster_url='https://images.example.org/poster.jpg'))
        self.assertEqual(saved['poster_url'], 'https://images.example.org/poster.jpg')
        for value in ('javascript:alert(1)', 'http://images.example.org/poster.jpg', 'https://user:secret@images.example.org/a'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.app.resources.save(candidate(poster_url=value))

    def test_source_canonical_alias_round_trips_from_discovery_to_save(self):
        from film_share.web_store import WebStore
        for configured, observed in [('https://www.swangpan.com/', 'https://swangpan.com/resource/one'),
                                     ('https://swangpan.com/', 'https://www.swangpan.com/resource/one')]:
            with self.subTest(configured=configured):
                with WebStore(self.app.web_path) as store:
                    store.update({'resource_sources': [{'id': 'swangpan', 'name': '资源', 'url': configured, 'enabled': True}]})
                suggestion = self.app.discover_resource('parse', {'source_id': 'swangpan', 'url': observed,
                    'content': '示例剧\n全24集\nhttps://pan.quark.cn/s/example'})
                payload = {key: suggestion[key] for key in ('title', 'year', 'season', 'description', 'source_page', 'baidu_url', 'quark_url', 'baidu_folder', 'quark_folder', 'poster_url')}
                self.assertEqual(self.app.save_resource(payload)['source_page'], observed)

    def test_invalid_links_fields_and_folders_do_not_partially_write(self):
        for change in [{'source_page': 'https://evil.example/'}, {'quark_url': 'https://pan.quark.cn.evil.example/s/a'},
                       {'quark_url': 'https://user:secret@pan.quark.cn/s/a'}, {'quark_url': 'https://pan.quark.cn:443/s/a'},
                       {'quark_folder': '../test'}, {'quark_folder': 'a/b'}, {'quark_url': ''},
                       {'id': True}, {'analysis': {'recommendation': 'once'}}, {'corrections': {'latest_episode': True}}]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.app.resources.save(candidate(**change))
        self.assertEqual(self.app.resources.list()['total'], 0)

    def test_draft_uses_progress_original_folder_and_current_account(self):
        saved = self.app.resources.save(candidate())
        settings = {'quark_account': 'q', 'quark_save_path': '/影视'}
        accounts = [{'drive': 'quark', 'account': 'q', 'enabled': True, 'linked': True}]
        plan = self.app.resources.plan(saved['id'], settings, accounts)
        self.assertEqual(plan['mode'], 'watch')
        self.assertEqual(plan['tasks'][0]['payload']['savepath'], '/影视/示-例-据（持续更新）')
        self.assertEqual(plan['tasks'][0]['payload']['update_subdir'], '.*')
        self.assertEqual(plan['tasks'][0]['execution'], 'scheduled')
        self.assertFalse(plan['submitted'])
        self.assertFalse(plan['tasks'][0]['payload']['update_subdir_resave_mode'])
        self.assertEqual(self.app.resources.plan(saved['id'], settings, [])['tasks'], [])
        complete = self.app.resources.save(candidate(description='全24集'))
        self.assertEqual(self.app.resources.plan(complete['id'], settings, accounts)['tasks'][0]['execution'], 'run_once')

    def test_unknown_evidence_blocks_draft_and_missing_folder_uses_configured_save_path(self):
        unknown = self.app.resources.save(candidate(description='1080P 资源'))
        self.assertEqual(self.app.resources.plan(unknown['id'], {}, [])['tasks'], [])
        missing = self.app.resources.save(candidate(quark_folder=''))
        settings = {'quark_account': 'q', 'quark_save_path': '/影视'}
        accounts = [{'drive': 'quark', 'account': 'q', 'enabled': True, 'linked': True}]
        plan = self.app.resources.plan(missing['id'], settings, accounts)
        self.assertEqual(plan['tasks'][0]['payload']['savepath'], '/影视')
        self.assertFalse(plan['blocked'])

    def test_http_discovery_requires_login_csrf_and_returns_saved_analysis(self):
        server = create_server('127.0.0.1', 0, self.temp.name)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        cookie = csrf = ''
        def request(path, data=None, headers=None):
            conn = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=10)
            h = {'Origin': f'http://127.0.0.1:{server.server_port}', 'Content-Type': 'application/json', 'Cookie': cookie, 'X-CSRF-Token': csrf, **(headers or {})}
            conn.request('GET' if data is None else 'POST', path, None if data is None else json.dumps(data).encode(), h)
            response = conn.getresponse()
            result = response.status, json.loads(response.read()), response.getheader('Set-Cookie')
            conn.close()
            return result
        try:
            self.assertEqual(request('/api/resources')[0], 401)
            status, session, header = request('/api/setup', {'password': 'resource-fixture-password'})
            cookie, csrf = header.split(';')[0], session['csrf']
            self.assertEqual(request('/api/resources/analyze', {'description': '更新至8集 共24集'})[1]['recommendation'], 'watch')
            self.assertEqual(request('/api/resources', candidate(), {'X-CSRF-Token': 'wrong'})[0], 403)
            status, saved, _ = request('/api/resources', candidate())
            self.assertEqual(status, 200)
            self.assertEqual(saved['analysis']['recommendation'], 'watch')
            self.assertEqual(request('/api/resources')[1]['total'], 1)
            self.assertEqual(request('/api/resources/plan', {'id': saved['id']})[1]['submitted'], False)
            self.assertEqual(request('/api/resources?page=bad')[0], 400)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == '__main__':
    unittest.main()
