"""Registration suggestions reuse exact metadata and never create share links."""
from contextlib import closing
from datetime import datetime, timezone
import http.client
import json
import tempfile
import threading
import types
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from film_share.models import Drive, Folder
from film_share.store import Store
from film_share.web_server import create_server
from film_share.web_services import WebApp


def record(title='正式片名', **changes):
    return {'title': title, 'year': 2026, 'season': 1, 'description': '连载中 共24集 更新至8集',
            'source_page': 'https://www.swangpan.com/resource/example',
            'baidu_url': 'https://pan.baidu.com/s/source?pwd=1234', 'quark_url': '',
            'baidu_folder': '来源原名', 'quark_folder': '', 'poster_url': '', **changes}


class ResourceCatalogTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.app = WebApp(self.temp.name)
        self.addCleanup(self.app.deliveries.close)
        self.app.save_settings({'cas_base_url':'http://fixture', 'cas_token':'fixture-private-token'})
        self.b = Folder(Drive.BAIDU, 'b', 'b1', '百-度-别-名', '/百-度-别-名')
        self.q = Folder(Drive.QUARK, 'q', 'q1', '夸克变体', '/夸克变体')
        self.folders = [self.b, self.q]
        self.accounts = [{'drive': 'baidu', 'account':'b', 'enabled':True, 'linked':True},
                         {'drive': 'quark', 'account':'q', 'enabled':True, 'linked':True}]
        self.raw = [{'name':'b', 'drive_type':'baidu', 'cookie':'private-cookie-b'},
                    {'name':'q', 'drive_type':'quark', 'cookie':'private-cookie-q'}]
        self.client = types.SimpleNamespace(read_data=lambda: {'accounts':self.raw, 'tasklist':[]})
        for folder in self.folders:
            self.app.catalog_titles.save(self.app.service_id(), folder, '正式片名', 0)
        for p in (patch.object(self.app.remote, 'folders', side_effect=lambda *_: list(self.folders)),
                  patch.object(self.app.remote, 'state', side_effect=lambda *_: {'accounts':self.accounts})):
            p.start(); self.addCleanup(p.stop)
        self.own = patch.object(self.app.own_shares, 'permanent', side_effect=AssertionError('cloud lookup forbidden'))
        self.own.start(); self.addCleanup(self.own.stop)

    def saved_share(self, folder, url):
        fingerprint = self.app.remote.validate_account(self.client, str(folder.drive), folder.account)
        key = self.app.catalog_shares.key(self.app.service_id(), str(folder.drive), folder.account,
                                         fingerprint, folder.folder_id, folder.path)
        self.app.catalog_shares.put(key, str(folder.drive), {'state':'verified', 'permanent':True, 'url':url,
            'verified_at':datetime.now(timezone.utc).isoformat()})

    def prefill(self, title='正式片名'):
        with patch('film_share.resource_catalog.CasClient', return_value=self.client):
            return self.app.resource_prefill(title)

    def test_titles_include_all_unique_current_titles_and_active_records(self):
        self.app.resources.save(record())
        self.app.resources.save(record(season=2))
        deleted = self.app.resources.save(record('已删除作品'))
        self.app.resources.delete(deleted['id'])
        self.folders.append(Folder(Drive.BAIDU, 'b', '', '虚拟父目录', '/虚拟父目录'))
        for index in range(60):
            self.app.resources.save(record(f'已登记作品{index:02}'))
        result = self.app.resource_titles()
        self.assertEqual(result['total'], 61)
        self.assertEqual(len(result['items']), 61)
        self.assertEqual(next(item for item in result['items'] if item['title']=='正式片名'),
                         {'title':'正式片名', 'folder_count':2, 'record_count':2})
        self.assertNotIn('已删除作品', [row['title'] for row in result['items']])
        self.assertNotIn('虚拟父目录', [row['title'] for row in result['items']])

    def test_prefill_separates_record_source_urls_from_saved_own_urls_without_writes(self):
        registered = self.app.resources.save(record())
        self.saved_share(self.b, 'https://pan.baidu.com/s/own?pwd=1234')
        self.saved_share(self.q, 'https://pan.quark.cn/s/own')
        before = self.app.catalog_shares.generation()
        with patch.object(self.client, 'read_data', wraps=self.client.read_data) as configuration:
            result = self.prefill()
        configuration.assert_called_once()
        self.assertEqual(result['title'], '正式片名')
        self.assertEqual([item['id'] for item in result['records']], [registered['id']])
        self.assertEqual(result['records'][0]['baidu_url'], 'https://pan.baidu.com/s/source?pwd=1234')
        self.assertEqual(result['records'][0]['baidu_folder'], '来源原名')
        self.assertEqual({item['share_url'] for item in result['folders']},
                         {'https://pan.baidu.com/s/own?pwd=1234', 'https://pan.quark.cn/s/own'})
        self.assertEqual(before, self.app.catalog_shares.generation())
        output = json.dumps(result, ensure_ascii=False)
        for secret in ('private-cookie', 'fixture-private-token', 'fingerprint'):
            self.assertNotIn(secret, output)

    def test_folder_only_selection_keeps_unknown_source_information_empty(self):
        result = self.prefill()
        self.assertEqual(result['records'], [])
        self.assertEqual(len(result['folders']), 2)
        self.assertTrue(all(item['share_url']=='' for item in result['folders']))
        self.assertTrue(result['warnings'])

    def test_same_title_variants_remain_choices_and_similar_titles_are_excluded(self):
        one = self.app.resources.save(record())
        two = self.app.resources.save(record(year=2020, season=2, baidu_url='https://pan.baidu.com/s/another-source'))
        self.app.resources.save(record('正式片名第二季'))
        result = self.prefill()
        self.assertEqual({item['id'] for item in result['records']}, {one['id'],two['id']})

    def test_confirmed_remote_binding_can_reuse_record_after_formal_title_rename(self):
        old = self.app.resources.save(record('登记旧片名'))
        self.app.remote.confirm(self.app.service_id(), old['work_key'], self.b)
        result = self.prefill()
        self.assertEqual(result['title'], '正式片名')
        self.assertEqual([item['id'] for item in result['records']], [old['id']])
        summary = next(item for item in self.app.resource_titles()['items'] if item['title']=='正式片名')
        self.assertEqual(summary['record_count'], 1)
        self.app.resources.delete(old['id'])
        self.assertEqual(self.prefill()['records'], [])

    def test_confirmed_imported_folder_binding_uses_exact_identity(self):
        imported = Folder(Drive.BAIDU,'b','i1','导入别名','/导入别名')
        old = self.app.resources.save(record('原登记名称'))
        self.app.catalog_titles.save(self.app.service_id(), imported, '导入正式片名', 0)
        with Store(self.app.core_path) as store:
            from film_share.catalog import work_from_fields
            store.upsert_work(work_from_fields(old['title'],old['year'],old['season']))
            store.upsert_folder(imported)
            store.confirm_link(old['work_key'], imported.drive, imported.account, imported.folder_id)
        result = self.prefill('导入正式片名')
        self.assertEqual([item['id'] for item in result['records']], [old['id']])

    def test_changed_account_or_unlinked_account_cannot_reuse_own_share(self):
        self.saved_share(self.b, 'https://pan.baidu.com/s/old-own')
        self.raw[0]['cookie'] = 'new-cookie'
        result = self.prefill()
        self.assertTrue(all(item['share_url']=='' for item in result['folders']))
        self.raw[0]['cookie'] = 'private-cookie-b'
        self.assertEqual(next(item for item in self.prefill()['folders'] if item['drive']=='baidu')['share_url'],
                         'https://pan.baidu.com/s/old-own')
        self.accounts[0]['linked'] = False
        self.assertTrue(all(item['share_url']=='' for item in self.prefill()['folders']))

    def test_service_change_during_saved_link_lookup_rejects_stale_selection(self):
        def changed():
            self.app.save_settings({'cas_base_url':'http://different', 'cas_token':'different'})
            return {'accounts':self.raw,'tasklist':[]}
        self.client.read_data = changed
        with self.assertRaisesRegex(ValueError, '变化|改变'):
            self.prefill()

    def test_formal_title_change_during_saved_link_lookup_rejects_stale_selection(self):
        def changed():
            self.app.catalog_titles.save(self.app.service_id(),self.b,'改后的正式片名',1)
            return {'accounts':self.raw,'tasklist':[]}
        self.client.read_data = changed
        with self.assertRaisesRegex(ValueError, '变化|改变'):
            self.prefill()

    def test_invalid_and_missing_titles_fail_without_network_or_source_guessing(self):
        for title in ('', '  ', 'a'*201, 'bad\nname', [], None, '不存在的片名'):
            with self.subTest(title=title), self.assertRaises(ValueError):
                self.app.resource_prefill(title)

    def test_new_title_can_prefill_exact_transfer_task_source(self):
        task = {'taskname': '夸克--新作品', 'shareurl': 'https://pan.quark.cn/s/source',
                'savepath': '/影视/新作品', 'account_name': 'q'}
        with patch.object(self.app.transfer_links, 'task_reader', return_value={
                'accounts': [{'name': 'q', 'drive_type': 'quark', 'enabled': True}],
                'tasklist': [task]}):
            result = self.prefill('新作品')
        self.assertEqual(result['records'], [])
        self.assertEqual(len(result['source_candidates']), 1)
        self.assertEqual(result['source_candidates'][0]['source_url'], task['shareurl'])
        self.assertFalse(result['source_candidates'][0]['needs_review'])

    def test_new_title_does_not_auto_choose_ambiguous_tasks(self):
        tasks = [
            {'taskname': '百度--重名作品', 'shareurl': 'https://pan.baidu.com/s/one',
             'savepath': '/影视/重名作品-A', 'account_name': 'b'},
            {'taskname': '百度--重名作品', 'shareurl': 'https://pan.baidu.com/s/two',
             'savepath': '/影视/重名作品-B', 'account_name': 'b'},
        ]
        with patch.object(self.app.transfer_links, 'task_reader', return_value={
                'accounts': [{'name': 'b', 'drive_type': 'baidu', 'enabled': True}],
                'tasklist': tasks}):
            result = self.prefill('重名作品')
        self.assertEqual(len(result['source_candidates']), 2)
        self.assertTrue(all(item['needs_review'] for item in result['source_candidates']))


class ResourceCatalogHttpTests(unittest.TestCase):
    def test_titles_and_prefill_require_login_and_validate_title_query(self):
        with tempfile.TemporaryDirectory() as temporary:
            server=create_server(port=0,data_dir=temporary)
            thread=threading.Thread(target=server.serve_forever,daemon=True); thread.start()
            registered=server.app.resources.save(record())
            connection=http.client.HTTPConnection('localhost',server.server_port,timeout=10)
            headers={'Content-Type':'application/json','Origin':f'http://localhost:{server.server_port}'}
            def get(path):
                connection.request('GET',path,headers=headers)
                response=connection.getresponse()
                return response.status,json.loads(response.read())
            try:
                self.assertEqual(get('/api/resources/titles')[0],401)
                self.assertEqual(get('/api/resources/prefill?'+urlencode({'title':'正式片名'}))[0],401)
                connection.request('POST','/api/setup',json.dumps({'password':'fixture-only-password'}),headers)
                response=connection.getresponse(); response.read()
                headers['Cookie']=response.getheader('Set-Cookie').split(';')[0]
                status,titles=get('/api/resources/titles')
                self.assertEqual(status,200); self.assertEqual(titles['total'],1)
                status,fill=get('/api/resources/prefill?'+urlencode({'title':'正式片名'}))
                self.assertEqual(status,200); self.assertEqual(fill['records'][0]['id'],registered['id'])
                for query in ('','?title=','?title=a&title=b','?title=a&extra=1','?title='+('a'*201)):
                    self.assertEqual(get('/api/resources/prefill'+query)[0],400,query)
            finally:
                connection.close(); server.shutdown(); server.server_close(); thread.join(2)
