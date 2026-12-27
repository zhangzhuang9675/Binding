import copy
import json
import sys
import threading
import types
import unittest
from unittest.mock import Mock, patch

from integrations import cas_followup_bridge as bridge


def item(fid, name, folder=False):
    return {'fid': fid, 'file_name': name, 'dir': folder, 'size': 42,
            'share_fid_token': 'must-never-leak'}


class Reply:
    def __init__(self, body):
        self.body = body

    def json(self):
        return self.body


class Quark:
    BASE_URL = 'https://drive-pc.quark.cn'

    def __init__(self, tree=None):
        self.tree = tree or {'root': []}
        self.calls = []
        self.token = {'status': 200, 'code': 0, 'data': {'stoken': 'SECRET'}}

    def get_fids(self, paths):
        return [{'fid': 'root', 'file_path': paths[0]}]

    def extract_url(self, url):
        return 'share', 'SECRET', 'root', []

    def get_stoken(self, *args):
        return self.token

    def _send_request(self, method, url, params=None, **kwargs):
        self.calls.append((url, dict(params)))
        files = self.tree[str(params['pdir_fid'])]
        if isinstance(files, Exception):
            raise files
        page, size = int(params['_page']), int(params['_size'])
        return Reply({'code': 0, 'data': {'list': files[(page-1)*size:page*size]},
                      'metadata': {'_total': len(files)}})


def environment(adapter=None):
    adapter = adapter or Quark()
    config = {'accounts': [{'name': 'exact', 'drive_type': 'quark', 'cookie': 'SECRET'}],
              'tasklist': [], 'unrelated': {'private': 'SECRET'}}
    return {'config_data': config, 'get_account_by_name': lambda name: (adapter, 'quark'),
            '_config_lock': threading.Lock(), '_reload_config_data': lambda: config,
            '_save_config_to_db': lambda cfg: True, 'is_login': lambda: True}


class Reads(unittest.TestCase):
    def test_registration_confirms_absence_only_from_a_complete_parent(self):
        adapter = Quark({'0': [item('parent', '我的作品', True)], 'parent': []})
        adapter.get_fids = lambda paths: []
        env = environment(adapter)
        def check():
            return bridge.snapshot_response(env, 'exact', '/我的作品/春山', registration=True)
        payload, status = check()
        self.assertEqual(status, 200)
        self.assertTrue(payload['data']['confirmed_absent'])
        adapter.tree['parent'] = OSError('offline')
        self.assertFalse(check()[0]['success'])
        adapter.tree['parent'] = [item('file', '春山')]
        self.assertFalse(check()[0]['success'])

    def test_exact_account_resolution_holds_configuration_lock(self):
        env = environment()
        adapter = Quark()
        def resolve(name):
            self.assertTrue(env['_config_lock'].locked())
            return adapter, 'quark'
        env['get_account_by_name'] = resolve
        response, status = bridge.snapshot_response(env, 'exact', '/shows')
        self.assertEqual(status, 200)
        self.assertEqual(response['data']['folder_id'], 'root')
        adapter.get_fids = lambda paths: [{'fid': 'root', 'file_path': '/different'}]
        self.assertFalse(bridge.snapshot_response(env, 'exact', '/shows')[0]['success'])

    def test_baidu_full_pages_nested_source_and_explicit_errors(self):
        def row(path, folder=False):
            return {'path': path, 'server_filename': path.rsplit('/', 1)[-1],
                    'isdir': int(folder), 'size': 9, 'private_token': 'SECRET'}
        tree = {'/shows': [row('/shows/a.mkv'), row('/shows/S1', True)],
                '/shows/S1': [row('/shows/S1/b.mkv')],
                '/shared': [row('/shared/Outer', True)],
                '/shared/Outer': [row('/shared/Outer/E01.mkv'), row('/shared/Outer/E02.mkv')]}
        calls = []
        def page(path, number, size):
            calls.append((path, number))
            return {'errno': 0, 'list': tree[path][(number-1)*size:number*size]}
        adapter = types.SimpleNamespace(
            _request=lambda method, url, params: Reply(page(params['dir'], int(params['page']), int(params['num']))),
            extract_url=lambda url: ('1id', 'SECRET', '/', []),
            _api_access_shared=lambda *args: {'errno': 0},
            _api_shared_paths=lambda url: {'uk': 123, 'shareid': 456, 'file_list': tree['/shared']},
            _api_list_shared_paths=lambda path, uk, sid, page, size: globals_page(path, page, size))
        globals_page = page
        env = environment()
        env['config_data']['accounts'][0]['drive_type'] = 'baidu'
        env['get_account_by_name'] = lambda name: (adapter, 'baidu')
        with patch.object(bridge, 'PAGE_SIZE', 1):
            data = bridge.snapshot_response(env, 'exact', '/shows')[0]['data']
            self.assertTrue(data['complete'])
            self.assertEqual(data['folder_id'], '/shows')
            self.assertEqual({f['path'] for f in data['files']}, {'/shows/a.mkv', '/shows/S1/b.mkv'})
            data = bridge.source_response(env, 'exact', 'https://pan.baidu.com/s/1id')[0]['data']
            self.assertTrue(data['complete'])
            self.assertEqual({f['path'] for f in data['files']}, {'E01.mkv', 'E02.mkv'})
        self.assertIn(('/shows', 3), calls)  # terminal empty page required without total
        for code, expected in [(-6, 'unavailable'), (-65, 'unavailable'), (4, 'unavailable'), (105, 'invalid')]:
            adapter._api_access_shared = lambda *args, code=code: {'errno': code}
            self.assertEqual(bridge.source_response(env, 'exact', 'https://pan.baidu.com/s/1id')[0]['data']['state'], expected)
        adapter._api_access_shared = lambda *args: (_ for _ in ()).throw(TimeoutError('SECRET'))
        self.assertEqual(bridge.source_response(env, 'exact', 'https://pan.baidu.com/s/1id')[0]['data']['state'], 'unavailable')

    def test_baidu_sharelink_prefix_alias_is_limited_to_same_parent_and_name(self):
        requested = '/sharelink1100073679849-656036063960882/后会友期'
        parent = '/sharelink1100073679849-656036063960882'
        returned = '/sharelink0-656036063960882/后会友期/E01.mkv'

        def row(path, name=None):
            return {'path': path, 'server_filename': name or path.rsplit('/', 1)[-1],
                    'isdir': 0, 'size': 9, 'private_token': 'SECRET'}

        tree = {
            parent: [{'path': requested, 'server_filename': '后会友期',
                      'isdir': 1, 'size': 0, 'private_token': 'SECRET'}],
            requested: [row(returned)],
        }
        adapter = types.SimpleNamespace(
            extract_url=lambda url: ('1id', 'SECRET', '/', []),
            _api_access_shared=lambda *args: {'errno': 0},
            _api_shared_paths=lambda url: {
                'uk': 1100073679849, 'shareid': 64444134775,
                'file_list': [{'path': requested, 'server_filename': '后会友期',
                               'isdir': 1, 'size': 0}],
            },
            _api_list_shared_paths=lambda path, uk, sid, page, size: {
                'errno': 0, 'list': tree.get(path, []),
            },
        )
        env = environment()
        env['config_data']['accounts'][0]['drive_type'] = 'baidu'
        env['get_account_by_name'] = lambda name: (adapter, 'baidu')

        data = bridge.source_response(env, 'exact', 'https://pan.baidu.com/s/1id')[0]['data']
        self.assertTrue(data['complete'])
        self.assertEqual(data['files'][0]['path'], 'E01.mkv')

        tree[requested] = [row('/sharelink0-other/后会友期/E01.mkv')]
        data = bridge.source_response(env, 'exact', 'https://pan.baidu.com/s/1id')[0]['data']
        self.assertEqual(data['state'], 'unavailable')

        tree[requested] = [row(returned, name='E02.mkv')]
        data = bridge.source_response(env, 'exact', 'https://pan.baidu.com/s/1id')[0]['data']
        self.assertEqual(data['state'], 'unavailable')

    def test_request_and_depth_limits_never_claim_complete(self):
        adapter = Quark({'root': [item('sub', 'S1', True)], 'sub': [item('a', 'a.mkv')]})
        for constant in ('MAX_REQUESTS', 'MAX_DEPTH'):
            with patch.object(bridge, constant, 0):
                self.assertFalse(bridge.snapshot_response(environment(adapter), 'exact', '/shows')[0]['data']['complete'])
        adapter.tree = {'root': [item('a', 'a.mkv'), item('a', 'duplicate.mkv')]}
        self.assertFalse(bridge.snapshot_response(environment(adapter), 'exact', '/shows')[0]['data']['complete'])

    def test_empty_baidu_listing_needs_an_existing_destination(self):
        env = environment()
        env['config_data']['accounts'][0]['drive_type'] = 'baidu'
        tree = {'/shows': [], '/': []}
        adapter = types.SimpleNamespace(_request=lambda method, url, params: Reply(
            {'errno': 0, 'list': tree[params['dir']]}))
        env['get_account_by_name'] = lambda name: (adapter, 'baidu')
        self.assertFalse(bridge.snapshot_response(env, 'exact', '/shows')[0]['data']['complete'])
        tree['/'].append({'path': '/shows', 'server_filename': 'shows', 'isdir': 1, 'size': 0})
        self.assertTrue(bridge.snapshot_response(env, 'exact', '/shows')[0]['data']['complete'])

    def test_exact_account_before_fallback(self):
        env = environment()
        env['get_account_by_name'] = lambda name: self.fail('resolver called')
        for name in ('', 'auto', 'missing'):
            self.assertFalse(bridge.snapshot_response(env, name, '/shows')[0]['success'])
        env['config_data']['accounts'] *= 2
        self.assertEqual(bridge.snapshot_response(env, 'exact', '/shows')[1], 409)

    def test_recursive_full_pagination_and_safe_fields(self):
        adapter = Quark({'root': [item('folder', 'S1', True), item('a', 'a.mkv')],
                         'folder': [item('b', 'b.mkv'), item('c', 'c.mkv')]})
        with patch.object(bridge, 'PAGE_SIZE', 1):
            payload, status = bridge.snapshot_response(environment(adapter), 'exact', '/shows')
        self.assertEqual(status, 200)
        self.assertTrue(payload['data']['complete'])
        self.assertEqual({f['path'] for f in payload['data']['files']},
                         {'/shows/a.mkv', '/shows/S1/b.mkv', '/shows/S1/c.mkv'})
        self.assertTrue(all(set(f) == {'fid', 'name', 'path', 'size'} for f in payload['data']['files']))
        self.assertNotIn('SECRET', str(payload))

    def test_limits_and_duplicate_cycles_are_incomplete(self):
        adapter = Quark({'root': [item('a', 'a.mkv'), item('b', 'b.mkv')]})
        with patch.object(bridge, 'MAX_ITEMS', 1):
            data = bridge.snapshot_response(environment(adapter), 'exact', '/shows')[0]['data']
        self.assertFalse(data['complete'])
        self.assertLessEqual(len(data['files']), 1)
        adapter.tree = {'root': [item('root', 'cycle', True)]}
        self.assertFalse(bridge.snapshot_response(environment(adapter), 'exact', '/shows')[0]['data']['complete'])

    def test_source_unwraps_only_outer_folder(self):
        adapter = Quark({'root': [item('outer', 'Show', True)],
                         'outer': [item('a', 'E01.mkv'), item('sub', 'Extras', True)],
                         'sub': [item('b', 'E02.mkv')]})
        data = bridge.source_response(environment(adapter), 'exact', 'https://pan.quark.cn/s/id')[0]['data']
        self.assertEqual(data['state'], 'available')
        self.assertTrue(data['complete'])
        self.assertEqual({f['path'] for f in data['files']}, {'E01.mkv', 'Extras/E02.mkv'})
        self.assertNotIn('SECRET', str(data))

    def test_source_invalid_only_explicit_evidence(self):
        adapter = Quark()
        for response, state in [({'status': 400, 'code': 41001, 'message': '分享已取消'}, 'invalid'),
                                ({'status': 401, 'code': 1, 'message': '登录失效'}, 'unavailable'),
                                ({'status': 500, 'code': 1, 'message': 'request error SECRET'}, 'unavailable')]:
            adapter.token = response
            payload, _ = bridge.source_response(environment(adapter), 'exact', 'https://pan.quark.cn/s/id')
            self.assertEqual(payload['data']['state'], state)
            self.assertNotIn('SECRET', str(payload))
        adapter.token = {'status': 200, 'data': {'stoken': 'SECRET'}}
        adapter.tree['root'] = TimeoutError('SECRET')
        self.assertEqual(bridge.source_response(environment(adapter), 'exact', 'https://pan.quark.cn/s/id')[0]['data']['state'], 'unavailable')

    def test_wrong_drive_and_invalid_paths_never_read(self):
        adapter = Quark()
        for path in ('relative', '/a/../b', '/a\x00'):
            self.assertEqual(bridge.snapshot_response(environment(adapter), 'exact', path)[1], 400)
        self.assertEqual(bridge.source_response(environment(adapter), 'exact', 'https://pan.baidu.com/s/id')[0]['data']['state'], 'unavailable')
        self.assertEqual(adapter.calls, [])


class Mutations(unittest.TestCase):
    def setUp(self):
        self.env = environment()
        self.task = {'taskname': 'show', 'account_name': 'exact', 'savepath': '/shows',
                     'shareurl': 'https://pan.quark.cn/s/old', 'pattern': '', 'shareurl_ban': 'old',
                     'extra': {'sort': 1}}
        self.current = copy.deepcopy(self.env['config_data'])
        self.current['tasklist'] = [copy.deepcopy(self.task), {'unrelated': True}]
        self.env['_reload_config_data'] = lambda: self.current
        self.saved = []
        self.env['_save_config_to_db'] = lambda cfg: self.saved.append(copy.deepcopy(cfg)) or True

    def mutate(self, action='remove', **extra):
        return bridge.task_response(self.env, {'expected': copy.deepcopy(self.task), 'action': action, **extra})

    def test_reload_exact_match_and_preserve_config(self):
        self.env['config_data']['tasklist'] = []  # stale globals must not win
        payload, code = self.mutate()
        self.assertEqual(code, 200)
        self.assertEqual(payload['data']['action'], 'remove')
        self.assertEqual(self.saved[0]['tasklist'], [{'unrelated': True}])
        self.assertEqual(self.saved[0]['unrelated'], self.current['unrelated'])
        self.assertNotIn('SECRET', str(payload))

    def test_stale_or_duplicate_full_dict_conflicts(self):
        self.current['tasklist'][0]['extra']['sort'] = 2
        self.assertEqual(self.mutate()[1], 409)
        self.current['tasklist'] = [copy.deepcopy(self.task), copy.deepcopy(self.task)]
        self.assertEqual(self.mutate()[1], 409)
        self.assertEqual(self.saved, [])

    def test_full_dict_type_equality_and_config_lock(self):
        self.current['tasklist'][0]['extra']['sort'] = True
        self.assertEqual(self.mutate()[1], 409)  # Python dict equality alone treats True == 1
        self.current['tasklist'][0] = copy.deepcopy(self.task)
        def reload_locked():
            self.assertTrue(self.env['_config_lock'].locked())
            return self.current
        def save_locked(cfg):
            self.assertTrue(self.env['_config_lock'].locked())
            return True
        self.env['_reload_config_data'] = reload_locked
        self.env['_save_config_to_db'] = save_locked
        self.assertEqual(self.mutate()[1], 200)

    def test_malformed_mutations_and_save_exception_are_safe(self):
        for payload in (None, [], {}, {'expected': {}, 'action': 'remove'},
                        {'expected': self.task, 'action': 'add'}):
            self.assertEqual(bridge.task_response(self.env, payload)[1], 400)
        self.env['_save_config_to_db'] = lambda cfg: (_ for _ in ()).throw(RuntimeError('SECRET'))
        payload, status = self.mutate()
        self.assertEqual(status, 502)
        self.assertNotIn('SECRET', str(payload))
        self.assertEqual(self.current['tasklist'][0], self.task)

    def test_replacement_only_allowed_fields(self):
        replacement = {'shareurl': 'https://pan.quark.cn/s/new', 'pattern': 'E02'}
        self.assertEqual(self.mutate('replace', replacement=replacement)[1], 200)
        result = self.saved[0]['tasklist'][0]
        expected = {**self.task, **replacement}
        expected.pop('shareurl_ban')
        self.assertEqual(result, expected)
        for bad in ({**replacement, 'savepath': '/else'}, {**replacement, 'shareurl': 'https://pan.baidu.com/s/new'}):
            self.assertEqual(self.mutate('replace', replacement=bad)[1], 400)
        restricted = {**replacement, 'update_subdir': '(?!)'}
        self.assertEqual(self.mutate('replace', replacement=restricted)[1], 200)
        self.assertEqual(self.saved[-1]['tasklist'][0]['update_subdir'], '(?!)')
        for unsafe in ('.*', '', None):
            self.assertEqual(self.mutate('replace', replacement={**replacement, 'update_subdir': unsafe})[1], 400)

    def test_refuses_unsafe_modes_running_and_failed_save(self):
        for field, value in [('replace', 'rename'), ('update_subdir_resave_mode', True)]:
            self.task[field] = value
            self.current['tasklist'][0] = copy.deepcopy(self.task)
            self.assertEqual(self.mutate('replace', replacement={'shareurl': 'https://pan.quark.cn/s/new', 'pattern': 'E02'})[1], 409)
            del self.task[field]
        self.current['tasklist'][0] = copy.deepcopy(self.task)
        self.env['_run_procs'] = {'manual': {'process': types.SimpleNamespace(poll=lambda: None)}}
        self.env['_run_procs_lock'] = threading.Lock()
        self.assertEqual(self.mutate()[1], 409)
        self.env['_run_procs'] = {}
        self.env['_save_config_to_db'] = lambda cfg: False
        before = copy.deepcopy(self.current)
        self.assertEqual(self.mutate()[1], 502)
        self.assertEqual(self.current, before)


class Routes(unittest.TestCase):
    def test_all_routes_authenticate_before_remote_reads_or_mutations(self):
        app = types.SimpleNamespace(routes={})
        app.add_url_rule = lambda path, name, fn, methods: app.routes.update({path: fn})
        request = types.SimpleNamespace(args={}, get_json=lambda silent=True: {})
        env = environment()
        env['is_login'] = lambda: False
        with patch.dict(sys.modules, {'flask': types.SimpleNamespace(jsonify=lambda p: p, request=request)}):
            bridge.register_routes(app, env)
            self.assertIn('/api/binding/followup/source-status', app.routes)
            for fn in app.routes.values():
                self.assertEqual(fn()[1], 401)


class SourceLinkStatus(unittest.TestCase):
    def probe(self, drive, adapter, url):
        env = environment()
        env['config_data']['accounts'][0]['drive_type'] = drive
        env['get_account_by_name'] = lambda name: (adapter, drive)
        result, status = bridge.source_status_response(env, {'account_name': 'exact', 'shareurl': url})
        self.assertEqual(status, 200)
        self.assertEqual(set(result['data']), {'state'})
        return result['data']['state']

    @staticmethod
    def reply(data, status=200):
        return types.SimpleNamespace(status_code=status, json=lambda: data)

    def test_quark_accesses_selected_directory_and_checks_a_sole_wrapper(self):
        adapter = Mock(BASE_URL='https://fixture.invalid')
        adapter._send_request.side_effect = [
            self.reply({'status': 200, 'data': {'stoken': 'secret'}}),
            self.reply({'code': 0, 'data': {'list': [item('child', 'folder', True)]}}),
            self.reply({'code': 0, 'data': {'list': [item('file', 'episode.mkv')]}})]
        fid = 'a' * 32
        url = f'https://pan.quark.cn/s/example?pwd=1234#/list/share/{fid}-Folder'
        self.assertEqual(self.probe('quark', adapter, url), 'available')
        token, detail, nested = adapter._send_request.call_args_list
        self.assertEqual(token.kwargs['json'], {'pwd_id': 'example', 'passcode': '1234'})
        self.assertEqual(detail.kwargs['params']['pdir_fid'], fid)
        self.assertEqual(detail.kwargs['params']['_size'], 2)
        self.assertEqual(nested.kwargs['params']['pdir_fid'], 'child')
        self.assertTrue(all(0 < call.kwargs['timeout'] <= 20 for call in (token, detail)))

    def test_only_a_successful_empty_quark_listing_is_empty(self):
        url = 'https://pan.quark.cn/s/example'
        for body, expected in [
                ({'code': 0, 'data': {'list': []}}, 'empty'),
                ({'code': 0, 'data': {'list': []}, 'metadata': {'_total': 1}}, 'unavailable'),
                ({'code': 0, 'data': {}}, 'unavailable')]:
            adapter = Mock(BASE_URL='https://fixture.invalid')
            adapter._send_request.side_effect = [self.reply({'code': 0, 'data': {'stoken': 'fixture'}}),
                                                 self.reply(body)]
            self.assertEqual(self.probe('quark', adapter, url), expected)

    def test_quark_rejects_unverified_access_and_classifies_errors(self):
        url = 'https://pan.quark.cn/s/example'
        for body, http, expected in [
            ({'code': 1, 'message': '分享已取消'}, 400, 'invalid'),
            ({'code': 1, 'message': '提取码错误'}, 400, 'access_denied'),
            ({'code': 1, 'message': '请先登录'}, 401, 'auth_required'),
            ({'code': 1, 'message': 'Forbidden'}, 403, 'unavailable'),
            ({'code': 1, 'message': '请核对验证码'}, 403, 'unavailable'),
            ({'code': 1, 'message': '分享已取消'}, 429, 'unavailable'),
            ({'code': 0, 'error_code': 123, 'data': {'stoken': 'secret'}}, 200, 'unavailable'),
            ({'code': 0, 'message': '令牌验证失败', 'data': {'stoken': 'secret'}}, 200, 'unavailable'),
            ({'code': 0, 'data': {}}, 200, 'unavailable')]:
            with self.subTest(body=body, http=http):
                adapter = Mock(BASE_URL='https://fixture.invalid')
                adapter._send_request.return_value = self.reply(body, http)
                self.assertEqual(self.probe('quark', adapter, url), expected)
                adapter._send_request.assert_called_once()
        adapter = Mock(BASE_URL='https://fixture.invalid')
        adapter._send_request.side_effect = [
            self.reply({'code': 0, 'data': {'stoken': 'token'}}), TimeoutError('secret')]
        self.assertEqual(self.probe('quark', adapter, url), 'unavailable')
        adapter.reset_mock()
        self.assertEqual(self.probe('quark', adapter, url + '#/unknown'), 'unavailable')
        adapter._send_request.assert_not_called()

    def test_baidu_public_root_protected_folder_and_unresolved_selection(self):
        url = 'https://pan.baidu.com/s/1example'
        adapter = Mock()
        adapter._api_shared_paths.return_value = {'share_uk': 1, 'shareid': 2, 'file_list': [
            {'fs_id': 123, 'isdir': 1, 'path': '/shows'}]}
        adapter._api_access_shared.return_value = {'errno': 0}
        adapter._api_list_shared_paths.return_value = {'errno': 0, 'list': []}
        self.assertEqual(self.probe('baidu', adapter, url), 'empty')
        adapter._api_access_shared.assert_not_called()
        self.assertEqual(self.probe('baidu', adapter, url + '?pwd=1234#/list/share/123'), 'empty')
        adapter._api_access_shared.assert_called_once_with(url, '1234')
        adapter._api_list_shared_paths.assert_called_with('/shows', 1, 2, page=1, size=2)
        self.assertEqual(self.probe('baidu', adapter, url + '#/list/path=%2Fshows%2FS1'), 'empty')
        adapter._api_list_shared_paths.assert_called_with('/shows/S1', 1, 2, page=1, size=2)
        self.assertEqual(self.probe('baidu', adapter, url + '#list/path=%2Fshows%2FS2'), 'empty')
        adapter._api_list_shared_paths.assert_called_with('/shows/S2', 1, 2, page=1, size=2)
        adapter._api_list_shared_paths.reset_mock()
        self.assertEqual(self.probe('baidu', adapter, url + '#list/path=%2F&parentPath=%2F'), 'empty')
        adapter._api_list_shared_paths.assert_called_once_with('/shows', 1, 2, page=1, size=2)
        adapter._api_list_shared_paths.return_value = {'errno': -6, 'list': []}
        self.assertEqual(self.probe('baidu', adapter, url), 'auth_required')
        adapter._api_list_shared_paths.return_value = {'errno': 0, 'list': [{'path': '/shows/ep.mp4', 'isdir': 0}]}
        self.assertEqual(self.probe('baidu', adapter, url), 'available')
        adapter._bfs_share_tree.return_value = ('/shows/S1', [])
        self.assertEqual(self.probe('baidu', adapter, url + '#/list/share/555'), 'available')
        adapter._api_list_shared_paths.assert_called_with('/shows/S1', 1, 2, page=1, size=2)
        adapter._bfs_share_tree.return_value = ('', [])
        for fragment in ('#/list/share/999', '#/list/path=%2Fother'):
            self.assertEqual(self.probe('baidu', adapter, url + fragment), 'unavailable')

    def test_baidu_invalid_login_access_code_and_rate_limit_are_distinct(self):
        for code, state in [(105, 'invalid'), (145, 'invalid'), (-6, 'auth_required'), (4, 'access_denied'),
                            (200025, 'access_denied'), (-62, 'unavailable'), (-65, 'unavailable'),
                            (-9, 'unavailable')]:
            with self.subTest(code=code):
                adapter = Mock()
                adapter._api_access_shared.return_value = {'errno': code}
                self.assertEqual(self.probe('baidu', adapter, 'https://pan.baidu.com/s/1id?pwd=1234'), state)
                adapter._api_shared_paths.assert_not_called()

    def test_baidu_public_page_without_metadata_reads_provider_status(self):
        url = 'https://pan.baidu.com/s/1example'
        for errno, state in [(105, 'invalid'), (4, 'access_denied'), (0, 'unavailable')]:
            with self.subTest(errno=errno):
                adapter = Mock()
                adapter._api_shared_paths.return_value = {}
                adapter._api_access_shared.return_value = {'errno': errno}
                self.assertEqual(self.probe('baidu', adapter, url), state)
                adapter._api_access_shared.assert_called_once_with(url, '')

    def test_baidu_explicit_revocation_without_roots_is_preserved(self):
        adapter = Mock()
        adapter._api_shared_paths.return_value = {'errno': 105}
        self.assertEqual(self.probe('baidu', adapter, 'https://pan.baidu.com/s/1id'), 'invalid')
        adapter._request.assert_not_called()

    def test_baidu_current_page_metadata_and_explicit_errors(self):
        root = {'shareid': 7, 'uk': 9, 'file_list': [{'path': '/file.mp4', 'isdir': 0}]}
        for extra, expected in [({}, 'available'), ({'code': 75}, 'unavailable'),
                                ({'errno': 0, 'error_code': 3}, 'unavailable'),
                                ({'error': 'Access denied'}, 'unavailable'),
                                ({'errmsg': '提取码错误'}, 'access_denied')]:
            with self.subTest(extra=extra):
                adapter = Mock()
                adapter._api_shared_paths.return_value = {}
                body = json.dumps({**root, **extra}, ensure_ascii=False)
                adapter._request.return_value.text = f'<script id="locals-data" type="application/json">{body}</script>'
                self.assertEqual(self.probe('baidu', adapter, 'https://pan.baidu.com/s/1example'), expected)
                adapter._api_access_shared.assert_not_called()

    def test_wrong_account_invalid_url_and_malformed_requests_do_not_read_provider(self):
        env = environment()
        resolve = Mock(side_effect=AssertionError('unexpected remote lookup'))
        env['get_account_by_name'] = resolve
        for payload, expected in [
            ({'account_name': 'removed', 'shareurl': 'https://pan.quark.cn/s/id'}, 'auth_required'),
            ({'account_name': 'exact', 'shareurl': 'https://other.invalid/s/id'}, 'unavailable'),
            ({'account_name': 'exact', 'shareurl': 'https://pan.quark.cn/not-a-share'}, 'unavailable')]:
            self.assertEqual(bridge.source_status_response(env, payload)[0]['data']['state'], expected)
        self.assertEqual(bridge.source_status_response(env, {'typo': 'x'})[1], 400)
        resolve.assert_not_called()


class ExecutionGuard(unittest.TestCase):
    def setUp(self):
        self.env = environment()
        self.task = {'taskname': 'show', 'shareurl': 'https://pan.quark.cn/s/id'}
        self.env['config_data']['tasklist'] = [self.task]
        self.app = types.SimpleNamespace(view_functions={}, add_url_rule=lambda *a, **kw: None)
        self.flask = types.SimpleNamespace(jsonify=lambda p: p, request=types.SimpleNamespace())

    def register(self):
        with patch.dict(sys.modules, {'flask': self.flask}):
            bridge.register_routes(self.app, self.env)

    def mutate(self):
        return bridge.task_response(self.env, {'expected': self.task, 'action': 'remove'})

    def test_scheduler_export_registration_window_is_guarded(self):
        def original(*args):
            self.assertEqual(self.mutate()[1], 409)  # no process yet: export -> Popen window
            return 'done'
        job = types.SimpleNamespace(id='main', func=original)
        def modify_job(job_id, **changes):
            self.assertEqual(job_id, 'main')
            job.func = changes['func']
        self.env.update(run_python=original, scheduler=types.SimpleNamespace(
            get_jobs=lambda: [job], modify_job=modify_job))
        self.register()
        self.assertIs(job.func, self.env['run_python'])
        self.assertEqual(job.func('script', 'config'), 'done')
        self.assertEqual(self.mutate()[1], 200)

    def test_scheduler_wrapper_records_a_durable_run(self):
        records = []
        class Store:
            def __init__(self, path): pass
            def start(self, **kwargs):
                records.append(('start', kwargs)); return 17
            def finish(self, run_id, status, *args, **kwargs):
                records.append(('finish', run_id, status, kwargs))
        def original(*args):
            return 'scheduled'
        job = types.SimpleNamespace(id='main', func=original)
        self.env.update(run_python=original, scheduler=types.SimpleNamespace(
            get_jobs=lambda: [job], modify_job=lambda job_id, **changes: setattr(job, 'func', changes['func'])) )
        self.env['config_data']['tasklist'] = [self.task]
        with patch.dict(sys.modules, {'film_share.engine_run_store': types.SimpleNamespace(EngineRunStore=Store)}), \
             patch.dict(__import__('os').environ, {'BINDING_REGISTRATION_DB': 'fixture.sqlite'}):
            self.register()
            self.assertEqual(job.func('script', 'config'), 'scheduled')
        self.assertEqual(records[0][0], 'start')
        self.assertEqual(records[-1][0:3], ('finish', 17, 'unknown'))

    def test_manual_stream_holds_lock_until_close_even_without_iteration(self):
        events = []
        class Stream:
            def __iter__(self):
                return self
            def __next__(self):
                events.append('next')
                return b'data'
            def close(self):
                events.append('close')
        def view():
            self.assertEqual(self.mutate()[1], 409)  # before Response exists
            return types.SimpleNamespace(is_streamed=True, response=Stream())
        self.app.view_functions['run_script_now'] = view
        self.register()
        response = self.app.view_functions['run_script_now']()
        self.assertEqual(self.mutate()[1], 409)
        self.assertEqual(self.app.view_functions['run_script_now']()[1], 409)
        closing = threading.Thread(target=response.response.close)
        closing.start()
        closing.join(timeout=2)
        self.assertFalse(closing.is_alive())
        response.response.close()  # idempotent; lock released from another thread
        self.assertEqual(events, ['close'])
        self.assertEqual(self.mutate()[1], 200)

    def test_manual_stream_exhaustion_and_nonstream_errors_release(self):
        for kind in ('nonstream', 'exception', 'stream'):
            with self.subTest(kind=kind):
                env = environment()
                def view():
                    if kind == 'exception':
                        raise RuntimeError('view failed')
                    return types.SimpleNamespace(is_streamed=kind == 'stream', response=iter([b'data']))
                app = types.SimpleNamespace(view_functions={'run_script_now': view}, add_url_rule=lambda *a, **kw: None)
                with patch.dict(sys.modules, {'flask': self.flask}):
                    bridge.register_routes(app, env)
                if kind == 'exception':
                    with self.assertRaises(RuntimeError):
                        app.view_functions['run_script_now']()
                else:
                    response = app.view_functions['run_script_now']()
                    if kind == 'stream':
                        self.assertEqual(list(response.response), [b'data'])
                lock = env['_binding_followup_execution_lock']
                self.assertTrue(lock.acquire(blocking=False))
                lock.release()

    def test_mutation_holds_execution_guard_through_reload_and_save(self):
        self.register()
        lock = self.env['_binding_followup_execution_lock']
        def reload_config():
            self.assertTrue(lock.locked())
            self.assertTrue(self.env['_config_lock'].locked())
            return self.env['config_data']
        self.env['_reload_config_data'] = reload_config
        self.env['_save_config_to_db'] = lambda cfg: lock.locked()
        self.assertEqual(self.mutate()[1], 200)
        self.assertFalse(lock.locked())


if __name__ == '__main__':
    unittest.main()