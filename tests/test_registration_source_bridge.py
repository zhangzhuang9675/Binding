import json
import types
import unittest
from unittest.mock import Mock, patch

from film_share.cas_client import CasClient
from integrations import cas_registration_source as source
from tests.test_followup_bridge import environment, item


def reply(body):
    return types.SimpleNamespace(status_code=200, json=lambda: body)


def baidu_row(path, *, directory=False, fid='20'):
    return {'path': path, 'server_filename': path.rsplit('/', 1)[1], 'isdir': int(directory),
            'fs_id': fid, 'size': 10, 'share_fid_token': 'PRIVATE'}


def scan(adapter, drive, url):
    env = environment()
    env['config_data']['accounts'][0]['drive_type'] = drive
    env['get_account_by_name'] = lambda name: (adapter, drive)
    body, status = source.registration_source(env, {'account_name': 'exact', 'shareurl': url})
    assert status == 200 and body['success'] and 'PRIVATE' not in str(body)
    return body['data']


class RegistrationSourceBridgeTests(unittest.TestCase):
    def test_baidu_root_uses_only_shared_roots_and_keeps_provider_metadata(self):
        adapter = Mock()
        directory = '/private/新剧 共24集'
        adapter._api_shared_paths.return_value = {'uk': 1, 'shareid': 2, 'title': '新剧',
            'description': '更新至第5集', 'bdstoken': 'PRIVATE',
            'file_list': [baidu_row(directory, directory=True)]}
        adapter._api_list_shared_paths.return_value = {'errno': 0, 'list': [baidu_row(directory + '/E05.mkv')]}
        data = scan(adapter, 'baidu', 'https://pan.baidu.com/s/test')
        self.assertEqual(data['state'], 'available')
        self.assertTrue(data['complete'])
        self.assertEqual(data['files'], [{'name':'E05.mkv', 'path':'新剧 共24集/E05.mkv', 'size':10}])
        self.assertEqual(data['labels'], ['新剧', '更新至第5集', '新剧 共24集'])
        adapter._api_access_shared.assert_not_called()
        adapter._api_list_shared_paths.assert_called_once_with(directory, 1, 2, page=1, size=200)

    def test_baidu_selected_file_and_directory_ignore_unrelated_share_title_and_siblings(self):
        adapter = Mock()
        adapter._api_shared_paths.return_value = {'share_uk': 5, 'shareid': 6, 'title': '另一作品 全100集',
            'file_list': [baidu_row('/a', directory=True, fid='1'), baidu_row('/b', directory=True, fid='2')]}
        adapter._api_access_shared.return_value = {'errno': 0}
        adapter._api_list_shared_paths.return_value = {'errno': 0, 'list': [baidu_row('/b/第2期.mp4')]}
        url = 'https://pan.baidu.com/s/test?pwd=1234'
        for fragment in ('#/list/share/2', '#/list/path=%2Fb'):
            data = scan(adapter, 'baidu', url + fragment)
            self.assertEqual(data['labels'], ['b'])
            self.assertEqual([f['path'] for f in data['files']], ['b/第2期.mp4'])
        data = scan(adapter, 'baidu', url + '#/list/path=%2Fb%2F第2期.mp4')
        self.assertEqual(data['files'][0]['path'], '第2期.mp4')
        self.assertEqual(data['title'], '')
        self.assertTrue(all(call.args[0] == '/b' for call in adapter._api_list_shared_paths.call_args_list))
        self.assertEqual(scan(adapter, 'baidu', url + '#/list/path=%2Fother')['state'], 'unavailable')

    def test_baidu_partial_roots_and_incomplete_scan_supply_no_progress(self):
        adapter = Mock()
        root = {'uk': 1, 'shareid': 2, 'file_list': {'total': 5, 'list': [baidu_row('/a', directory=True)]}}
        adapter._api_shared_paths.return_value = root
        self.assertFalse(scan(adapter, 'baidu', 'https://pan.baidu.com/s/sample')['complete'])
        root['file_list']['total'] = 1
        adapter._api_list_shared_paths.return_value = {'errno': 0, 'list': [baidu_row('/a/E01.mp4')]}
        with patch.object(source, 'MAX_PAGES', 0):
            result = scan(adapter, 'baidu', 'https://pan.baidu.com/s/sample')
        self.assertEqual((result['files'],result['complete']), ([],False))
        adapter._api_list_shared_paths.assert_not_called()

    def test_quark_read_scopes_files_and_titles_to_selected_item(self):
        selected = 'd' * 32
        adapter = Mock(BASE_URL='https://example.invalid')
        count = 0
        def request(method, endpoint, params, **kwargs):
            nonlocal count
            if endpoint.endswith('/token'):
                self.assertEqual(method, 'POST')
                return reply({'status': 200, 'code': 0, 'data': {'stoken': 'PRIVATE'}})
            self.assertTrue(endpoint.endswith('/detail'))
            self.assertEqual(method, 'GET')
            count += 1
            rows = [item(selected,'实测 全12集',True)] if params['pdir_fid'] == '0' else [item('f','S01E11.mp4')]
            return reply({'code': 0, 'data': {'list': rows, 'share': {'title':'公共分享 完结', 'share_desc':'更新至11集'}},
                          'metadata': {'_total': len(rows)}})
        adapter._send_request.side_effect = request
        base = 'https://pan.quark.cn/s/sample?pwd=abcd'
        data = scan(adapter, 'quark', base)
        self.assertTrue(data['complete'])
        self.assertEqual(data['labels'], ['公共分享 完结','更新至11集','实测 全12集'])
        data = scan(adapter, 'quark', base + '#/list/share/' + selected + '-forged')
        self.assertEqual((data['labels'], data['title']), (['实测 全12集'], ''))
        self.assertEqual(data['files'][0]['path'], '实测 全12集/S01E11.mp4')
        self.assertEqual(count, 4)

    def test_quark_selected_directory_accepts_share_tree_total(self):
        selected = 'e' * 32
        rows = [item(f'f{index}', f'E{index:02d}.mkv') for index in range(1, 7)]
        adapter = Mock(BASE_URL='https://example.invalid')

        def request(method, endpoint, params, **kwargs):
            if endpoint.endswith('/token'):
                return reply({'status': 200, 'code': 0, 'data': {'stoken': 'PRIVATE'}})
            self.assertTrue(endpoint.endswith('/detail'))
            if params['pdir_fid'] == '0':
                listing, total = [item(selected, '实测目录', True)], 1
            else:
                listing, total = rows, 7
            return reply({'code': 0, 'data': {'list': listing,
                                               'share': {'file_num': 1}},
                          'metadata': {'_total': total}})

        adapter._send_request.side_effect = request
        data = scan(adapter, 'quark',
                    'https://pan.quark.cn/s/sample#/list/share/' + selected)

        self.assertEqual(data['state'], 'available')
        self.assertTrue(data['complete'])
        self.assertEqual(len(data['files']), len(rows))

    def test_quark_file_selection_uses_provider_name_empty_and_errors_have_no_evidence(self):
        selected = 'f' * 32
        adapter = Mock(BASE_URL='https://example.invalid')
        adapter._send_request.side_effect = [
            reply({'code': 0, 'data': {'stoken': 'PRIVATE'}}),
            reply({'code': 0, 'data': {'list': [item(selected, '第4期.mp4')]}})]
        url = 'https://pan.quark.cn/s/sample'
        data = scan(adapter, 'quark', url + '#/list/share/' + selected + '-spoof')
        self.assertEqual(data['files'][0]['name'], '第4期.mp4')
        adapter._send_request.side_effect = [reply({'code': 0, 'data': {'stoken': 'PRIVATE'}}),
                                             reply({'code': 0, 'data': {'list': []}})]
        self.assertEqual(scan(adapter,'quark',url)['state'], 'empty')
        adapter._send_request.side_effect = [reply({'code': 1,'message':'分享已取消'})]
        result = scan(adapter,'quark',url)
        self.assertEqual((result['state'],result['complete']), ('invalid',False))
        adapter._send_request.reset_mock()
        self.assertEqual(scan(adapter, 'quark', url + '#unknown')['state'], 'unavailable')
        adapter._send_request.assert_not_called()

    def test_client_uses_only_dedicated_read_endpoint(self):
        def transport(method, path, payload):
            self.assertEqual((method,path), ('POST','/api/binding/followup/registration-source'))
            self.assertEqual(payload, {'account_name':'exact','shareurl':'https://pan.baidu.com/s/test'})
            return 200, json.dumps({'success':True,'data':{'state':'empty','complete':True,'files':[]}}).encode()
        client = CasClient('https://example.invalid', 'fixture', transport)
        self.assertEqual(client.registration_source('exact','https://pan.baidu.com/s/test')['state'], 'empty')

    def test_conflicting_provider_errors_never_certify_a_listing(self):
        adapter = Mock(BASE_URL='https://example.invalid')
        for error, http in [({'error_code': -6}, 200), ({}, 403)]:
            body = {'code': 0, 'data': {'list': [item('x','S01E99.mp4')]}, **error}
            adapter._send_request.side_effect = [reply({'code': 0, 'data': {'stoken':'secret'}}),
                                                 types.SimpleNamespace(status_code=http, json=lambda: body)]
            self.assertFalse(scan(adapter, 'quark','https://pan.quark.cn/s/sample')['complete'])
