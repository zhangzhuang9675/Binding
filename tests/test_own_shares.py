import copy
import tempfile
import types
import unittest
import json
from pathlib import Path

from film_share.remote_library import service_identity


class OwnSharesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'web.sqlite3'
        self.credentials = lambda: ('http://fixture', 'fixture')
        self.service = service_identity(*self.credentials())
        self.file = {'fid': '3', 'name': 'S01E03.mkv', 'path': '/shows/S01E03.mkv', 'size': 123}
        self.snapshot = {'account_name': 'q', 'drive_type': 'quark', 'complete': True, 'files': [self.file]}
        self.share = {'account_name': 'q', 'drive_type': 'quark', 'savepath': '/shows',
                      'owned': True, 'complete': True, 'state': 'available',
                      'permanent': True,
                      'url': 'https://pan.quark.cn/s/mine',
                      'files': [{**self.file, 'path': 'S01E03.mkv'}]}
        self.calls = []
        self.client = types.SimpleNamespace(
            followup_snapshot=lambda *_: copy.deepcopy(self.snapshot),
            own_share=self.own_share)

    def own_share(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return copy.deepcopy(self.share)

    def ensure(self, episode_numbers=None, **kwargs):
        from film_share.own_shares import OwnShares
        core = OwnShares(self.path, self.credentials, client_factory=lambda *_: self.client)
        return core.ensure(self.service, 'q', 'quark', '/shows', episode_numbers or [3], 1, **kwargs)

    def test_only_returns_link_after_actual_destination_and_share_match(self):
        result = self.ensure(source_url='https://pan.quark.cn/s/original')
        self.assertEqual(result['state'], 'verified')
        self.assertEqual(result['url'], self.share['url'])
        self.assertTrue(result['verified_at'])
        self.assertEqual(self.calls[0][1].get('require_permanent'), True)

    def test_registration_requires_the_same_issue_part_in_the_owned_folder_and_share(self):
        from film_share.own_shares import OwnShares
        from film_share.remote_library import account_fingerprint
        account = {'name': 'q', 'drive_type': 'quark', 'enabled': True}
        self.client.read_data = lambda: {'accounts': [account], 'tasklist': []}
        path = '/节目 第四季'
        resource = {'title': '节目', 'season': 4}
        binding = {'resource': resource, 'folder_id': 'folder', 'source_urls': ['https://pan.quark.cn/s/source'],
                   'target': {'drive': 'quark', 'account': 'q', 'path': path,
                              'account_fingerprint': account_fingerprint(account)}}
        file = {'fid': 'file', 'size': 200, 'name': '第8期下.mkv', 'path': path + '/第8期下.mkv'}
        self.snapshot.update(folder_id='folder', files=[file])
        self.share.update(savepath=path, folder_id='folder', files=[{'path': '第8期上.mkv', 'size': 200}])
        verify = OwnShares(self.path, self.credentials, lambda *_: self.client).ensure_registered
        wanted = [[4, '期', 8, ['下']]]
        self.assertEqual(verify(self.service, binding, wanted)['state'], 'waiting_files')
        self.share['files'][0]['path'] = file['name']
        self.assertEqual(verify(self.service, binding, wanted)['state'], 'verified')
        self.assertEqual(self.calls[-1][1]['expected_folder_id'], 'folder')
        self.assertEqual(verify(self.service, binding, [[4, '期', 8, ['上']]])['state'], 'waiting_files')
        # A complete edition proves a named part only when that exact file is also visible in the share.
        bare = {**file, 'fid': 'bare', 'name': '第8期.mkv', 'path': path + '/第8期.mkv'}
        whole = {**file, 'fid': 'whole', 'name': '第8期完整版.mkv', 'path': path + '/第8期完整版.mkv'}
        self.snapshot['files'] = [bare, whole]
        self.share['files'][0]['path'] = bare['name']
        self.assertEqual(verify(self.service, binding, wanted)['state'], 'waiting_files')
        full = [[4, '期', 8, []]]
        self.assertEqual(verify(self.service, {**binding, 'required_full': full}, full)['state'], 'waiting_files')
        self.share['files'][0]['path'] = whole['name']
        self.assertEqual(verify(self.service, binding, wanted)['state'], 'verified')
        self.assertEqual(verify(self.service, {**binding, 'required_full': full}, full)['state'], 'verified')
        self.assertEqual(verify(self.service, binding, wanted, 'https://pan.quark.cn/s/source?pwd=abcd')['state'],
                         'needs_review')

    def test_temporary_share_never_authorizes_update_notification(self):
        self.share['permanent'] = False
        result = self.ensure(source_url='https://pan.quark.cn/s/original')
        self.assertNotEqual(result['state'], 'verified')
        self.assertFalse(result.get('url'))
        self.assertIn('永久', result['reason'])

    def test_missing_permanent_marker_never_authorizes_update_notification(self):
        self.share.pop('permanent')
        result = self.ensure(source_url='https://pan.quark.cn/s/original')
        self.assertNotEqual(result['state'], 'verified')
        self.assertFalse(result.get('url'))

    def test_episode_limit_matches_parser_for_long_running_series(self):
        episode = {'fid': '1001', 'name': 'S01E1001.mkv',
                   'path': '/shows/S01E1001.mkv', 'size': 123}
        self.snapshot['files'] = [episode]
        self.share['files'] = [{**episode, 'path': 'S01E1001.mkv'}]
        result = self.ensure(episode_numbers=[1001], source_url='https://pan.quark.cn/s/original')
        self.assertEqual(result['state'], 'verified')

    def test_source_metadata_or_incomplete_destination_never_authorizes_sharing(self):
        for change in ({'complete': False}, {'files': []}, {'account_name': 'other'}):
            self.snapshot = {**self.snapshot, **change}
            self.assertNotEqual(self.ensure()['state'], 'verified')
            self.assertEqual(self.calls, [])

    def test_share_must_be_owned_and_exact_destination_with_matching_visible_bytes(self):
        base = copy.deepcopy(self.share)
        for change in ({'owned': False}, {'account_name': 'other'}, {'savepath': '/another'},
                       {'complete': False}, {'files': []},
                       {'files': [{**base['files'][0], 'size': 122}]}):
            self.share = {**base, **change}
            self.assertNotEqual(self.ensure()['state'], 'verified', change)
            self.assertFalse(self.ensure().get('url'))

    def test_source_link_is_never_used_as_own_share(self):
        result = self.ensure(provided_url='https://pan.quark.cn/s/original?pwd=abcd',
                             source_url='https://pan.quark.cn/s/original')
        self.assertEqual(result['state'], 'needs_review')
        self.assertFalse(result.get('url'))
        self.assertEqual(self.calls, [])

    def test_source_share_id_remains_excluded_when_source_selects_a_fragment_folder(self):
        result = self.ensure(source_url='https://pan.quark.cn/s/mine#list/share/source-folder')
        self.assertEqual(result['state'], 'needs_review')
        self.assertFalse(result.get('url'))

    def test_service_switch_during_verification_returns_no_link(self):
        def change(*args, **kwargs):
            self.credentials = lambda: ('http://other', 'other')
            return copy.deepcopy(self.share)
        self.client.own_share = change
        from film_share.own_shares import OwnShares
        core = OwnShares(self.path, lambda: self.credentials(), client_factory=lambda *_: self.client)
        result = core.ensure(self.service, 'q', 'quark', '/shows', [3], 1)
        self.assertNotEqual(result['state'], 'verified')
        self.assertFalse(result.get('url'))

    def test_destination_changing_during_share_validation_never_sends_stale_file(self):
        first = copy.deepcopy(self.snapshot)
        reads = []
        def snapshot(*_):
            reads.append(True)
            value = copy.deepcopy(first)
            if len(reads) > 1:
                value['files'][0]['size'] = 456
            return value
        self.client.followup_snapshot = snapshot
        result = self.ensure()
        self.assertEqual(result['state'], 'waiting_files')
        self.assertFalse(result.get('url'))


class PermanentShareFailureTests(unittest.TestCase):
    def test_provider_failure_reasons_are_specific_and_do_not_expose_remote_details(self):
        from film_share.own_shares import OwnShares
        credentials = lambda: ('http://fixture', 'fixture')
        codes = {
            'no_shareable_files': ('needs_review', '没有可分享的文件'),
            'share_history_unavailable': ('unavailable', '分享记录暂时无法读取'),
            'share_history_incomplete': ('unavailable', '分享记录未能完整核对'),
            'share_lookup_unavailable': ('unavailable', '链接或提取码读取失败'),
            'folder_lookup_unavailable': ('unavailable', '无法读取所选网盘目录'),
            'share_verification_unavailable': ('needs_review', '有效性或目录归属未能确认'),
            'share_creation_unknown': ('unknown', '不会重复创建'),
        }
        for code, (state, message) in codes.items():
            with self.subTest(code=code):
                response = {'state': state, 'reason_code': code,
                            'message': 'private-provider-body', 'url': 'private-share-url'}
                client = types.SimpleNamespace(own_share=lambda *a, **kw: response)
                core = OwnShares(None, credentials, client_factory=lambda *_: client)
                result = core.permanent(service_identity(*credentials()), 'q', 'quark', '/shows', 'root')
                self.assertEqual(result['state'], state)
                self.assertIn(message, result['reason'])
                self.assertNotIn('private-', str(result))
                self.assertNotIn('url', result)


class Reply:
    def __init__(self, body):
        self.body = body

    def json(self):
        return self.body


class ShareBridgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.adapter = types.SimpleNamespace(
            cookie='fixture-private-cookie', BASE_URL='https://drive-pc.quark.cn',
            get_fids=lambda paths: [{'fid': 'root', 'file_path': paths[0]}],
            extract_url=lambda url: ('mine', '', '0', []),
            get_stoken=lambda *_: {'code': 0, 'status': 200, 'data': {'stoken': 'private'}},
            _send_request=self.request)
        self.writes = []
        self.fail_create = False
        self.root_id = 'root'
        self.env = {'config_data': {'accounts': [{'name': 'q', 'drive_type': 'quark'}]},
                    'get_account_by_name': lambda _: (self.adapter, 'quark'),
                    '_binding_share_db': Path(self.temp.name) / 'engine-shares.sqlite3'}

    def request(self, method, url, params=None, json=None, **kwargs):
        endpoint = url.rsplit('/1/clouddrive/', 1)[-1]
        if endpoint == 'file/info/path_list':
            self.assertEqual(kwargs.get('timeout'), 20)
            return Reply({'code': 0, 'data': [{'fid': 'root', 'file_path': '/shows'}]})
        if endpoint == 'share/sharepage/token':
            self.assertEqual(kwargs.get('timeout'), 20)
            return Reply({'code': 0, 'status': 200, 'data': {'stoken': 'private'}})
        if endpoint == 'share':
            self.writes.append(json)
            if self.fail_create:
                raise TimeoutError('SECRET')
            return Reply({'code': 0, 'data': {'task_id': 'task'}})
        if endpoint == 'task':
            return Reply({'code': 0, 'data': {'status': 2, 'share_id': 'sid'}})
        if endpoint == 'share/password':
            return Reply({'code': 0, 'data': {'share_url': 'https://pan.quark.cn/s/mine'}})
        if endpoint == 'share/sharepage/detail':
            items = ([{'fid': self.root_id, 'file_name': 'shows', 'dir': True, 'size': 0}]
                     if params['pdir_fid'] == '0' else
                     [{'fid': '3', 'file_name': 'S01E03.mkv', 'dir': False, 'size': 123}])
            return Reply({'code': 0, 'data': {'is_owner': 1, 'list': items}, 'metadata': {'_total': len(items)}})
        self.fail(endpoint)

    def call(self, **kwargs):
        from integrations.cas_share_bridge import share_response
        return share_response(self.env, {'account_name': 'q', 'savepath': '/shows', **kwargs})

    def test_automatic_share_is_exact_directory_and_reused_after_restart(self):
        payload, status = self.call()
        self.assertEqual(status, 200)
        self.assertEqual(payload['data']['state'], 'available')
        self.assertTrue(payload['data']['owned'])
        self.assertEqual(self.writes[0]['fid_list'], ['root'])
        payload, _ = self.call()
        self.assertEqual(payload['data']['state'], 'available')
        self.assertEqual(len(self.writes), 1)

    def test_unknown_create_is_durable_and_never_replayed(self):
        self.fail_create = True
        first, _ = self.call()
        self.fail_create = False
        second, _ = self.call()
        self.assertEqual(first['data']['state'], 'unknown')
        self.assertEqual(second['data']['state'], 'unknown')
        self.assertEqual(len(self.writes), 1)
        self.assertNotIn('SECRET', str(first))

    def test_manual_other_folder_is_rejected_even_when_accessible_and_owned(self):
        self.root_id = 'other-folder'
        payload, _ = self.call(share_url='https://pan.quark.cn/s/mine')
        self.assertNotEqual(payload['data']['state'], 'available')
        self.assertFalse(payload['data'].get('url'))
        self.assertEqual(self.writes, [])

    def test_disabled_or_ambiguous_account_cannot_create(self):
        for accounts in ([{'name': 'q', 'enabled': False}], [{'name': 'q'}, {'name': 'q'}]):
            self.env['config_data']['accounts'] = accounts
            self.assertNotEqual(self.call()[1], 200)
        self.assertEqual(self.writes, [])

    def test_pending_task_resumes_after_reopen_without_second_creation(self):
        original = self.request
        ready = False
        def request(method, url, **kwargs):
            if url.endswith('/task') and not ready:
                return Reply({'code': 0, 'data': {'status': 0}})
            return original(method, url, **kwargs)
        self.adapter._send_request = request
        self.assertEqual(self.call()[0]['data']['state'], 'pending')
        self.env.pop('_binding_owned_share_lock', None)
        ready = True
        self.assertEqual(self.call()[0]['data']['state'], 'available')
        self.assertEqual(len(self.writes), 1)

    def test_cached_share_rechecks_ownership_and_does_not_recreate_on_invalid_read(self):
        self.assertEqual(self.call()[0]['data']['state'], 'available')
        self.root_id = 'unexpected-root'
        self.assertEqual(self.call()[0]['data']['state'], 'needs_review')
        self.assertEqual(len(self.writes), 1)

    def test_cookie_refresh_reuses_existing_directory_share_after_owner_recheck(self):
        self.assertEqual(self.call()[0]['data']['state'], 'available')
        self.adapter.cookie = 'refreshed-same-user-cookie'
        self.assertEqual(self.call()[0]['data']['state'], 'available')
        self.assertEqual(len(self.writes), 1)

    def test_unowned_or_incomplete_quark_share_does_not_pass(self):
        original = self.request
        for changes in ({'is_owner': 0}, {'is_owner': None}):
            def request(method, url, **kwargs):
                reply = original(method, url, **kwargs)
                if url.endswith('/share/sharepage/detail'):
                    reply.body['data'].update(changes)
                return reply
            self.adapter._send_request = request
            self.assertNotEqual(self.call(share_url='https://pan.quark.cn/s/mine')[0]['data']['state'], 'available')

    def test_account_identity_change_during_remote_reads_invalidates_share(self):
        original = self.request
        def request(method, url, **kwargs):
            reply = original(method, url, **kwargs)
            if url.endswith('/share/sharepage/detail'):
                self.adapter.cookie = 'changed-account-cookie'
            return reply
        self.adapter._send_request = request
        self.assertNotEqual(self.call(share_url='https://pan.quark.cn/s/mine')[0]['data']['state'], 'available')

    def test_folder_resolution_uses_bounded_request_not_unbounded_upstream_helper(self):
        self.adapter.get_fids = lambda _: (_ for _ in ()).throw(AssertionError('unbounded helper'))
        self.assertEqual(self.call()[0]['data']['state'], 'available')

    def test_share_token_uses_bounded_request_not_unbounded_upstream_helper(self):
        self.adapter.get_stoken = lambda *_: (_ for _ in ()).throw(AssertionError('unbounded helper'))
        self.assertEqual(self.call()[0]['data']['state'], 'available')

    def test_running_transfer_holds_back_share_creation_and_verification(self):
        self.env['_run_procs'] = {'running': {'process': types.SimpleNamespace(poll=lambda: None)}}
        self.assertEqual(self.call()[0]['data']['state'], 'waiting_files')
        self.assertEqual(self.writes, [])


class BaiduShareBridgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = {'path': '/shows', 'server_filename': 'shows', 'fs_id': 42, 'isdir': 1, 'size': 0}
        self.file = {'path': '/shows/S01E03.mkv', 'server_filename': 'S01E03.mkv', 'fs_id': 43,
                     'isdir': 0, 'size': 123}
        self.records = [{'shareId': 7, 'fsIds': [42]}]
        self.writes = []
        self.adapter = types.SimpleNamespace(
            cookie='private-cookie', _get_bdstoken=lambda: 'private-token',
            _request=self.request,
            extract_url=lambda _: ('1mine', 'abcd', '/', []),
            _api_access_shared=lambda *_: {'errno': 0},
            _api_shared_paths=lambda *_: {'shareid': 7, 'uk': 8, 'file_list': [copy.deepcopy(self.root)]},
            _api_list_shared_paths=lambda path, uk, sid, page, size: {
                'errno': 0, 'list': [copy.deepcopy(self.root if path == '/' else self.file)] if page == 1 else []})
        self.env = {'config_data': {'accounts': [{'name': 'b', 'drive_type': 'baidu'}]},
                    'get_account_by_name': lambda _: (self.adapter, 'baidu'),
                    '_binding_share_db': Path(self.temp.name) / 'engine-shares.sqlite3'}

    def request(self, method, url, params=None, data=None):
        if url.endswith('/api/list'):
            return Reply({'errno': 0, 'list': [copy.deepcopy(self.root)]})
        if url.endswith('/share/set'):
            self.writes.append((copy.deepcopy(data), copy.deepcopy(params)))
            return Reply({'errno': 0, 'shareid': 7, 'link': 'https://pan.baidu.com/s/1mine'})
        if url.endswith('/share/record'):
            return Reply({'errno': 0, 'list': copy.deepcopy(self.records) if params['page'] == '1' else []})
        self.fail(url)

    def call(self, **changes):
        from integrations.cas_share_bridge import share_response
        return share_response(self.env, {'account_name': 'b', 'savepath': '/shows', **changes})

    def test_create_and_verify_uses_only_exact_directory_fsid(self):
        payload, status = self.call()
        self.assertEqual(status, 200)
        self.assertEqual(payload['data']['state'], 'available')
        self.assertEqual(payload['data']['files'][0]['path'], 'S01E03.mkv')
        body, params = self.writes[0]
        self.assertEqual(json.loads(body['fid_list']), [42])
        self.assertEqual((body['period'], body['schannel']), ('0', '4'))
        self.assertIn('pwd=', payload['data']['url'])
        self.assertNotIn('private', str(payload))
        self.assertEqual(self.call()[0]['data']['state'], 'available')
        self.assertEqual(len(self.writes), 1)

    def test_accessible_share_must_exist_in_authenticated_account_records_with_exact_root(self):
        for records in ([], [{'shareId': 8, 'fsIds': [42]}], [{'shareId': 7, 'fsIds': [99]}],
                        [{'shareId': 7, 'fsIds': [42, 99]}]):
            self.records = records
            result, _ = self.call(share_url='https://pan.baidu.com/s/1mine?pwd=abcd')
            self.assertEqual(result['data']['state'], 'needs_review')
            self.assertFalse(result['data'].get('url'))
        self.assertEqual(self.writes, [])


class ShareClientTests(unittest.TestCase):
    def test_unsupported_engine_never_receives_share_mutation(self):
        from film_share.cas_client import CasClient, CasError
        calls = []
        def transport(method, path, body):
            calls.append((method, path))
            return 200, b'{"success":true,"data":{}}'
        with self.assertRaises(CasError):
            CasClient('http://fixture', 'fixture', transport=transport).own_share('q', '/shows')
        self.assertEqual(calls, [('GET', '/api/binding/capabilities')])

    def test_share_request_is_explicit_and_does_not_replay_unknown_response(self):
        from film_share.cas_client import CasClient, UnknownOutcome
        calls = []
        def transport(method, path, body):
            calls.append((method, path, body))
            if method == 'GET':
                return 200, b'{"success":true,"data":{"owned_shares":true}}'
            raise TimeoutError('private')
        with self.assertRaises(UnknownOutcome):
            CasClient('http://fixture', 'fixture', transport=transport).own_share('q', '/shows')
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[-1][2], {'account_name': 'q', 'savepath': '/shows', 'share_url': ''})
