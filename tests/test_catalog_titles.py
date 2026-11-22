"""Formal titles are local metadata, scoped to an exact directory identity."""
import http.client
import json
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timezone
from unittest.mock import patch

from film_share.catalog_titles import CatalogTitles, auto_formal_title
from film_share.models import Drive, Folder
from film_share.web_server import create_server
from film_share.web_services import WebApp


class CatalogTitleStorageTests(unittest.TestCase):
    def test_auto_formal_title_removes_english_media_tags_and_symbols(self):
        self.assertEqual(auto_formal_title('X-现在就出发 第四季'), '现在就出发 第四季')
        self.assertEqual(auto_formal_title('Z 折-月-亮'), '折月亮')
        self.assertEqual(auto_formal_title('书丨倦一梦（4K）'), '书倦一梦')
        self.assertEqual(auto_formal_title('天道（2008）1080P'), '天道2008')
        self.assertEqual(auto_formal_title('The Bear'), 'The Bear')

    def test_default_edit_reset_and_revision_survive_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = directory + '/titles.sqlite3'
            folder = Folder(Drive.BAIDU, 'account', 'fid', '原目录', '/影视/原目录')
            titles = CatalogTitles(path)
            self.assertEqual(titles.metadata('service', folder), {
                'formal_title': '原目录', 'title_customized': False, 'title_revision': 0})
            self.assertEqual(titles.save('service', folder, '  正式片名  ', 0), {
                'formal_title': '正式片名', 'title_customized': True, 'title_revision': 1})
            reopened = CatalogTitles(path)
            self.assertEqual(reopened.metadata('service', folder)['formal_title'], '正式片名')
            self.assertEqual(reopened.save('service', folder, None, 1), {
                'formal_title': '原目录', 'title_customized': False, 'title_revision': 2})
            with self.assertRaisesRegex(ValueError, '刷新'):
                titles.save('service', folder, '过期修改', 0)
            # Default follows the raw name when it changes; overrides never rename it.
            renamed = replace(folder, name='新原名')
            self.assertEqual(titles.metadata('service', renamed)['formal_title'], '新原名')

    def test_default_formal_title_is_cleaned_and_explicit_same_title_stays_customized(self):
        with tempfile.TemporaryDirectory() as directory:
            path = directory + '/titles.sqlite3'
            folder = Folder(Drive.BAIDU, 'account', 'fid', 'Z 折-月-亮（4K）', '/影视/Z 折-月-亮（4K）')
            titles = CatalogTitles(path)
            self.assertEqual(titles.metadata('service', folder), {
                'formal_title': '折月亮', 'title_customized': False, 'title_revision': 0})
            saved = titles.save('service', folder, '折月亮', 0)
            self.assertEqual(saved['formal_title'], '折月亮')
            self.assertTrue(saved['title_customized'])
            with closing(sqlite3.connect(path)) as db:
                row = db.execute('SELECT title,customized FROM catalog_titles').fetchone()
            self.assertEqual(row, ('折月亮', 1))
            manual = titles.save('service', folder, '我的正式片名', 1)
            self.assertEqual(manual['formal_title'], '我的正式片名')
            self.assertTrue(manual['title_customized'])
            reset = titles.save('service', folder, None, 2)
            self.assertEqual(reset['formal_title'], '折月亮')
            self.assertFalse(reset['title_customized'])

    def test_existing_catalog_title_schema_migrates_default_marker(self):
        with tempfile.TemporaryDirectory() as directory:
            path = directory + '/titles.sqlite3'
            with closing(sqlite3.connect(path)) as db, db:
                db.execute('''CREATE TABLE catalog_titles (
                    service TEXT NOT NULL, drive TEXT NOT NULL, account TEXT NOT NULL,
                    folder_id TEXT NOT NULL, path TEXT NOT NULL, title TEXT,
                    revision INTEGER NOT NULL, PRIMARY KEY(service,drive,account,folder_id,path))''')
                db.execute("INSERT INTO catalog_titles VALUES ('service','baidu','account','fid',?,NULL,3)",
                           ('/影视/Z 折-月-亮（4K）',))
            folder = Folder(Drive.BAIDU, 'account', 'fid', 'Z 折-月-亮（4K）', '/影视/Z 折-月-亮（4K）')
            titles = CatalogTitles(path)
            self.assertEqual(titles.metadata('service', folder), {
                'formal_title': '折月亮', 'title_customized': False, 'title_revision': 3})
            with closing(sqlite3.connect(path)) as db:
                self.assertIn('customized', {row[1] for row in db.execute('PRAGMA table_info(catalog_titles)')})
                self.assertEqual(db.execute('SELECT customized FROM catalog_titles').fetchone()[0], 0)

    def test_scope_includes_service_drive_account_id_and_path(self):
        with tempfile.TemporaryDirectory() as directory:
            titles = CatalogTitles(directory + '/titles.sqlite3')
            folder = Folder(Drive.BAIDU, 'account', 'fid', '原目录', '/影视/原目录')
            titles.save('service', folder, '正式片名', 0)
            for service, target in [('other', folder), ('service', replace(folder, drive=Drive.QUARK)),
                    ('service', replace(folder, account='other')), ('service', replace(folder, folder_id='other')),
                    ('service', replace(folder, path='/other'))]:
                with self.subTest(service=service, target=target):
                    self.assertFalse(titles.metadata(service, target)['title_customized'])

    def test_read_using_existing_write_transaction_does_not_take_another_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            titles = CatalogTitles(directory + '/titles.sqlite3')
            folder = Folder(Drive.BAIDU, 'account', 'fid', '原目录', '/影视/原目录')
            titles.save('service', folder, '正式片名', 0)
            with closing(sqlite3.connect(titles.path)) as db:
                db.execute('BEGIN IMMEDIATE')
                self.assertEqual(titles.metadata('service', folder, db=db)['formal_title'], '正式片名')


class CatalogTitleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.app = WebApp(self.temp.name)
        self.addCleanup(self.app.deliveries.close)
        self.rows = [
            {'drive': 'baidu', 'account': 'b', 'folder_id': 'b1', 'name': '影视', 'path': '/影视'},
            {'drive': 'baidu', 'account': 'b', 'folder_id': 'b2', 'name': '变体剧名', 'path': '/影视/变体剧名'},
            {'drive': 'baidu', 'account': 'other', 'folder_id': 'b2', 'name': '变体剧名', 'path': '/影视/变体剧名'},
            {'drive': 'quark', 'account': 'q', 'folder_id': 'q1', 'name': '缺失父目录中的剧', 'path': '/未收录父目录/缺失父目录中的剧'}]
        self.app.import_inventory(self.rows)
        self.target = {key: self.rows[1][key] for key in ('drive', 'account', 'folder_id', 'path')}

    def edit(self, title='正式片名', revision=0, **changes):
        return self.app.catalog_title({**self.target, 'formal_title': title, 'title_revision': revision, **changes})

    def child(self):
        return self.app.inventory_tree(drive='baidu', account='b', parent='/影视')['folders'][0]

    def test_tree_defaults_edit_restart_and_resync_keep_raw_names(self):
        self.assertEqual(self.child()['formal_title'], '变体剧名')
        self.edit()
        self.assertEqual(self.child()['name'], '变体剧名')
        self.assertEqual(self.child()['path'], '/影视/变体剧名')
        self.assertEqual(self.child()['formal_title'], '正式片名')
        self.app.import_inventory(self.rows)
        reopened = WebApp(self.temp.name)
        self.addCleanup(reopened.deliveries.close)
        self.assertEqual(reopened.inventory_tree(drive='baidu', account='b', parent='/影视')['folders'][0]['formal_title'], '正式片名')

    def test_custom_title_search_keeps_ancestors_and_does_not_match_other_account(self):
        self.edit()
        roots = self.app.inventory_tree(search='正式')['groups']
        self.assertEqual(len(roots), 1)
        self.assertEqual((roots[0]['drive'], roots[0]['account']), ('baidu', 'b'))
        self.assertEqual(roots[0]['folders'][0]['path'], '/影视')
        self.assertFalse(roots[0]['folders'][0]['matched'])
        child = self.app.inventory_tree(drive='baidu', account='b', parent='/影视', search='正式')['folders'][0]
        self.assertTrue(child['matched'])
        self.assertEqual(child['name'], '变体剧名')
        self.assertEqual(self.app.inventory_tree(drive='baidu', account='other', parent='/影视')['folders'][0]['formal_title'], '变体剧名')

    def test_default_display_title_search_uses_cleaned_title_without_changing_raw_name(self):
        self.app.import_inventory([{
            'drive': 'baidu', 'account': 'b', 'folder_id': 'clean',
            'name': 'Z 折-月-亮（4K）', 'path': '/影视/Z 折-月-亮（4K）'}])
        result = self.app.inventory_tree(drive='baidu', account='b', parent='/影视', search='折月亮')
        self.assertEqual(result['folders'][0]['display_title'], '折月亮')
        self.assertEqual(result['folders'][0]['formal_title'], '折月亮')
        self.assertFalse(result['folders'][0]['title_customized'])
        self.assertEqual(result['folders'][0]['name'], 'Z 折-月-亮（4K）')

    def test_cleaned_default_formal_title_survives_rescan_and_reset(self):
        folder = {
            'drive': 'baidu', 'account': 'b', 'folder_id': 'clean-rescan',
            'name': 'X 折-月-亮 第二季（1080P）',
            'path': '/影视/X 折-月-亮 第二季（1080P）'}
        self.app.import_inventory([folder])
        target = {key: folder[key] for key in ('drive', 'account', 'folder_id', 'path')}

        row = self.app.inventory_tree(drive='baidu', account='b', parent='/影视')['folders'][0]
        self.assertEqual(row['formal_title'], '折月亮 第二季')
        self.assertFalse(row['title_customized'])

        self.assertEqual(self.app.catalog_title({**target, 'formal_title': '折月亮特别版',
                                                   'title_revision': 0})['formal_title'], '折月亮特别版')
        self.app.import_inventory([folder])
        row = self.app.inventory_tree(drive='baidu', account='b', parent='/影视')['folders'][0]
        self.assertEqual(row['formal_title'], '折月亮特别版')
        self.assertTrue(row['title_customized'])

        self.assertEqual(self.app.catalog_title({**target, 'formal_title': None,
                                                   'title_revision': 1})['formal_title'], '折月亮 第二季')
        row = self.app.inventory_tree(drive='baidu', account='b', parent='/影视')['folders'][0]
        self.assertEqual(row['formal_title'], '折月亮 第二季')
        self.assertFalse(row['title_customized'])

    def test_invalid_or_stale_edits_do_not_change_metadata(self):
        invalid = ['', '   ', 'a' * 201, '第一行\n第二行', 'name\x00', 'name\t', 'name\x7f', 42, [], {}]
        for title in invalid:
            with self.subTest(title=title), self.assertRaises(ValueError):
                self.edit(title)
        for change in ({'path': '/影视/../other'}, {'path': '/影视//other'}, {'path': '/'},
                       {'path': '/wrong'}, {'path': '/影视\\wrong'}, {'folder_id': ''},
                       {'folder_id': 'unknown'}, {'account': 'absent'}, {'drive': '115'},
                       {'title_revision': True}, {'title_revision': -1}, {'extra': 1}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.edit(**change)
        for payload in (None, [], 'bad', {}, self.target):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                self.app.catalog_title(payload)
        self.assertEqual(self.child()['title_revision'], 0)
        self.edit()
        with self.assertRaisesRegex(ValueError, '刷新'):
            self.edit('过期片名')
        self.assertEqual(self.child()['formal_title'], '正式片名')

    def test_virtual_parent_cannot_be_edited(self):
        group = next(g for g in self.app.inventory_tree()['groups'] if g['drive'] == 'quark')
        virtual = group['folders'][0]
        self.assertEqual(virtual['formal_title'], '未收录父目录')
        self.assertFalse(virtual['title_customized'])
        with self.assertRaises(ValueError):
            self.app.catalog_title({'drive': 'quark', 'account': 'q', 'folder_id': '', 'path': virtual['path'],
                                    'formal_title': '错误', 'title_revision': 0})

    def test_reset_restores_default_and_service_change_isolates_saved_alias(self):
        self.edit()
        self.assertEqual(self.edit(None, 1)['formal_title'], '变体剧名')
        self.assertFalse(self.child()['title_customized'])
        self.edit('新正式片名', 2)
        self.app.save_settings({'cas_base_url': 'http://other', 'cas_token': 'fixture'})
        self.assertEqual(self.child()['formal_title'], '变体剧名')

    def test_remote_index_takes_precedence_over_stale_import_for_edits(self):
        live = Folder(Drive.BAIDU, 'b', 'b2', '新目录', '/影视/新目录')
        with patch.object(self.app.remote, 'folders', return_value=[live]):
            with self.assertRaises(ValueError):
                self.edit()
            updated = self.edit(path=live.path)
            self.assertEqual(updated['formal_title'], '正式片名')

    def test_preview_uses_latest_formal_title_even_when_share_url_is_cached(self):
        self.app.save_settings({'cas_base_url': 'http://fixture', 'cas_token': 'fixture',
                                'message_template': '《{title}》\n{baidu_url}'})
        self.edit()
        folder = Folder(Drive.BAIDU, 'b', 'b2', '变体剧名', '/影视/变体剧名')
        result = {'state': 'verified', 'permanent': True, 'url': 'https://pan.baidu.com/s/fixture?pwd=1234',
                  'verified_at': datetime.now(timezone.utc).isoformat(timespec='seconds')}
        with patch.object(self.app.remote, 'folders', return_value=[folder]), \
                patch.object(self.app.remote, 'state', return_value={'accounts': [
                    {'drive': 'baidu', 'account': 'b', 'enabled': True, 'linked': True}]}), \
                patch.object(self.app.remote, 'validate_account', return_value='a' * 64), \
                patch.object(self.app.own_shares, 'permanent', return_value=result) as verify:
            first = self.app.catalog_share_preview(self.target)
            self.assertIn('《正式片名》', first['text'])
            self.edit('修改后的正式片名', 1)
            second = self.app.catalog_share_preview(self.target)
            self.assertIn('《修改后的正式片名》', second['text'])
            self.assertNotIn('变体剧名', second['text'])
            self.assertEqual(second['formal_title'], '修改后的正式片名')
            self.assertFalse(second['sent'])
            self.assertTrue(second['links_verified'])
            self.assertFalse(second['links_verified_online'])
            self.assertIn(result['url'], second['text'])
            verify.assert_called_once()
        self.assertEqual(self.app.deliveries.list(), [])

    def test_preview_rejects_service_change_or_disappearing_directory(self):
        folder = Folder(Drive.BAIDU, 'b', 'b2', '变体剧名', '/影视/变体剧名')
        def change_service(payload, **_):
            self.app.save_settings({'cas_base_url': 'http://new', 'cas_token': 'fixture'})
            return {'state': 'verified', 'permanent': True, 'url': 'https://pan.baidu.com/s/fixture'}
        with patch.object(self.app.remote, 'folders', return_value=[folder]), \
                patch.object(self.app.remote, 'state', return_value={'accounts': [
                    {'drive': 'baidu', 'account': 'b', 'enabled': True, 'linked': True}]}), \
                patch.object(self.app, 'catalog_share', side_effect=change_service) as lookup:
            with self.assertRaises(ValueError):
                self.app.catalog_share_preview(self.target)
            lookup.assert_called_once()
        self.app.save_settings({'cas_base_url': '', 'clear_cas_token': True})
        with patch.object(self.app, 'catalog_share', return_value={'state': 'verified', 'permanent': True,
                'url': 'https://pan.baidu.com/s/fixture'}), \
                patch.object(self.app, '_all_folders', return_value=[]):
            with self.assertRaises(ValueError):
                self.app.catalog_share_preview(self.target)


class CatalogTitleHttpTests(unittest.TestCase):
    def test_title_and_preview_routes_require_admin_session_and_csrf(self):
        with tempfile.TemporaryDirectory() as directory:
            server = create_server(port=0, data_dir=directory)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            connection = http.client.HTTPConnection('localhost', server.server_port, timeout=10)
            headers = {'Origin': f'http://localhost:{server.server_port}', 'Content-Type': 'application/json'}
            try:
                for route in ('/api/inventory/title', '/api/inventory/share-preview'):
                    connection.request('POST', route, '{}', headers)
                    response = connection.getresponse()
                    self.assertEqual(response.status, 401)
                    response.read()
                connection.request('POST', '/api/setup', json.dumps({'password': 'fixture-only-password'}), headers)
                response = connection.getresponse()
                self.assertEqual(response.status, 200)
                cookie = response.getheader('Set-Cookie').split(';')[0]
                session = json.loads(response.read())
                headers['Cookie'] = cookie
                for route in ('/api/inventory/title', '/api/inventory/share-preview'):
                    connection.request('POST', route, '{}', headers)
                    response = connection.getresponse()
                    self.assertEqual(response.status, 403)
                    response.read()
                headers['X-CSRF-Token'] = session['csrf']
                folder = {'drive': 'baidu', 'account': 'b', 'folder_id': 'b1', 'name': '原目录', 'path': '/原目录'}
                connection.request('POST', '/api/inventory/import', json.dumps({'folders': [folder]}), headers)
                response = connection.getresponse()
                self.assertEqual(response.status, 200)
                response.read()
                payload = {key: folder[key] for key in ('drive', 'account', 'folder_id', 'path')}
                payload.update(formal_title='正式片名', title_revision=0)
                connection.request('POST', '/api/inventory/title', json.dumps(payload), headers)
                response = connection.getresponse()
                self.assertEqual(response.status, 200)
                self.assertEqual(json.loads(response.read())['formal_title'], '正式片名')
                connection.request('POST', '/api/inventory/share-preview', '{}', headers)
                response = connection.getresponse()
                self.assertEqual(response.status, 400)
                self.assertIn('error', json.loads(response.read()))
            finally:
                connection.close()
                server.shutdown()
                server.server_close()
                thread.join(2)
