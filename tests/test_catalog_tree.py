import tempfile
import unittest
from unittest.mock import patch

from film_share.web_services import WebApp
from film_share.models import Drive, Folder


class CatalogTreeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = WebApp(self.temp.name)
        self.app.import_inventory([
            {'drive': drive, 'account': account, 'folder_id': fid, 'name': path.rsplit('/', 1)[-1], 'path': path}
            for drive, account, fid, path in [
                ('baidu', 'b', 'b1', '/影视'), ('baidu', 'b', 'b2', '/影视/热播剧'),
                ('baidu', 'b', 'b3', '/影视/热播剧/第一季'), ('baidu', 'b', 'b4', '/综艺'),
                ('quark', 'q', 'q1', '/影视'), ('quark', 'q', 'q2', '/影视/其他剧'),
                ('quark', 'import', 'i1', '/缺失父目录/导入作品')]])

    def tearDown(self):
        self.app.deliveries.close()
        self.temp.cleanup()

    def test_root_groups_do_not_flatten_nested_directories(self):
        result = self.app.inventory_tree()
        groups = {(g['drive'], g['account']): g for g in result['groups']}
        self.assertEqual([f['path'] for f in groups['baidu', 'b']['folders']], ['/影视', '/综艺'])
        root = groups['baidu', 'b']['folders'][0]
        self.assertTrue(root['has_children'])
        self.assertEqual(root['folder_id'], 'b1')
        self.assertEqual([f['path'] for f in groups['quark', 'q']['folders']], ['/影视'])
        self.assertFalse(groups['quark', 'import']['folders'][0]['folder_id'])

    def test_child_query_and_search_preserve_hierarchy_and_accounts(self):
        result = self.app.inventory_tree(drive='baidu', account='b', parent='/影视')
        self.assertEqual([f['path'] for f in result['folders']], ['/影视/热播剧'])
        roots = self.app.inventory_tree(search='热播剧')['groups']
        self.assertEqual(len(roots), 1)
        self.assertEqual(roots[0]['folders'][0]['path'], '/影视')
        self.assertFalse(roots[0]['folders'][0]['matched'])
        result = self.app.inventory_tree(drive='baidu', account='b', parent='/影视', search='热播剧')
        self.assertTrue(result['folders'][0]['matched'])

    def test_configured_sync_root_lists_its_children_as_the_account_root(self):
        state = {'accounts': [{
            'drive': 'baidu', 'account': 'b', 'enabled': True, 'linked': True,
            'sync_root_path': '/影视',
        }, {
            'drive': 'quark', 'account': 'q', 'enabled': True, 'linked': True,
            'sync_root_path': '/影视',
        }]}
        with patch.object(self.app.remote, 'state', return_value=state):
            result = self.app.inventory_tree()
            group = result['groups'][0]
            direct = self.app.inventory_tree(drive='baidu', account='b')
            quark = next(item for item in result['groups'] if item['drive'] == 'quark' and item['account'] == 'q')
            quark_direct = self.app.inventory_tree(drive='quark', account='q')

        self.assertEqual([folder['path'] for folder in group['folders']], ['/影视/热播剧'])
        self.assertEqual([folder['path'] for folder in direct['folders']], ['/影视/热播剧'])
        self.assertEqual(group['folders'][0]['name'], '热播剧')
        self.assertEqual([folder['path'] for folder in quark['folders']], ['/影视/其他剧'])
        self.assertEqual([folder['path'] for folder in quark_direct['folders']], ['/影视/其他剧'])

    def test_share_rejects_unlinked_import_and_mismatched_identity(self):
        payload = {'drive': 'baidu', 'account': 'b', 'folder_id': 'b1', 'path': '/影视'}
        with patch.object(self.app.own_shares, 'permanent', create=True) as share:
            with self.assertRaises(ValueError):
                self.app.catalog_share(payload)
            share.assert_not_called()

    def test_copy_requires_live_index_and_passes_exact_directory_to_verifier(self):
        self.app.save_settings({'cas_base_url': 'http://fixture', 'cas_token': 'fixture'})
        account = {'drive': 'baidu', 'account': 'b', 'enabled': True, 'linked': True}
        folder = Folder(Drive.BAIDU, 'b', 'b1', '影视', '/影视')
        payload = {'drive': 'baidu', 'account': 'b', 'folder_id': 'b1', 'path': '/影视'}
        result = {'state': 'verified', 'permanent': True, 'url': 'https://pan.baidu.com/s/fixture?pwd=1234'}
        with patch.object(self.app.remote, 'state', return_value={'accounts': [account]}), \
                patch.object(self.app.remote, 'folders', return_value=[folder]), \
                patch.object(self.app.remote, 'validate_account'), \
                patch.object(self.app.own_shares, 'permanent', return_value=result) as verify:
            self.assertEqual(self.app.catalog_share(payload), result)
            verify.assert_called_once_with(self.app.service_id(), 'b', 'baidu', '/影视', folder_id='b1')
            verify.reset_mock()
            for invalid in ({**payload, 'folder_id': 'other'}, {**payload, 'path': '/其他'}):
                with self.assertRaises(ValueError):
                    self.app.catalog_share(invalid)
            verify.assert_not_called()

    def test_unverified_share_cannot_escape_as_successful_copy(self):
        self.app.save_settings({'cas_base_url': 'http://fixture', 'cas_token': 'fixture'})
        with patch.object(self.app.remote, 'state', return_value={'accounts': [
                {'drive': 'baidu', 'account': 'b', 'enabled': True, 'linked': True}]}), \
                patch.object(self.app.remote, 'folders', return_value=[Folder(Drive.BAIDU, 'b', 'b1', '影视', '/影视')]), \
                patch.object(self.app.remote, 'validate_account'), \
                patch.object(self.app.own_shares, 'permanent', return_value={
                    'state': 'needs_review', 'reason': '永久有效期未确认', 'url': 'https://pan.baidu.com/s/unverified'}):
            with self.assertRaisesRegex(ValueError, '永久有效期未确认'):
                self.app.catalog_share({'drive': 'baidu', 'account': 'b', 'folder_id': 'b1', 'path': '/影视'})

    def test_permanent_client_payload_and_single_attempt(self):
        from film_share.cas_client import CasClient
        import json
        calls = []
        def transport(method, path, body):
            calls.append((method, path, body))
            data = {'owned_shares': True} if method == 'GET' else {'state': 'available'}
            return 200, json.dumps({'success': True, 'data': data}).encode()
        CasClient('http://fixture', 'fixture', transport).own_share(
            'b', '/影视', require_permanent=True, expected_folder_id='b1')
        self.assertEqual(calls[-1][2], {'account_name': 'b', 'savepath': '/影视', 'share_url': '',
                                       'require_permanent': True, 'expected_folder_id': 'b1'})

    def test_invalid_tree_paths_and_incomplete_identity_rejected(self):
        for query in ({'parent': '../bad'}, {'drive': 'baidu'},
                      {'drive': 'baidu', 'account': 'b', 'parent': '/影视/../其他'}):
            with self.subTest(query=query), self.assertRaises(ValueError):
                self.app.inventory_tree(**query)
