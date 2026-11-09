"""Permanent catalog links require current, exact folder ownership and expiry evidence."""
import copy
import types
import unittest

from film_share.own_shares import OwnShares
from film_share.remote_library import service_identity
from tests import test_own_shares as fixtures


class CatalogShareTests(unittest.TestCase):
    def setUp(self):
        self.credentials = lambda: ('http://fixture', 'fixture')
        self.service = service_identity(*self.credentials())
        self.calls = []
        self.share = {'state': 'available', 'owned': True, 'permanent': True,
                      'account_name': 'q', 'drive_type': 'quark', 'savepath': '/shows',
                      'folder_id': 'root', 'url': 'https://pan.quark.cn/s/mine'}
        def share(*args, **kwargs):
            self.calls.append((args, kwargs))
            return copy.deepcopy(self.share)
        self.client = types.SimpleNamespace(own_share=share)
        self.core = OwnShares(None, lambda: self.credentials(), client_factory=lambda *_: self.client)

    def call(self, **changes):
        return self.core.permanent(self.service, 'q', 'quark', '/shows', 'root', **changes)

    def test_exact_permanent_directory_share_returns_copyable_link(self):
        result = self.call()
        self.assertEqual(result['state'], 'verified')
        self.assertTrue(result['permanent'])
        self.assertEqual(result['url'], self.share['url'])
        self.assertEqual(self.calls[0][1], {'require_permanent': True, 'expected_folder_id': 'root'})

    def test_missing_or_temporary_expiry_evidence_never_returns_a_link(self):
        for permanent in (False, None, 1):
            self.share['permanent'] = permanent
            self.assertFalse(self.call().get('url'))

    def test_different_account_folder_or_provider_is_not_copyable(self):
        original = copy.deepcopy(self.share)
        for change in ({'account_name': 'other'}, {'drive_type': 'baidu'},
                       {'savepath': '/different'}, {'folder_id': 'changed'}, {'owned': False},
                       {'url': 'https://pan.baidu.com/s/mine'}):
            self.share = {**original, **change}
            self.assertFalse(self.call().get('url'), change)

    def test_unfinished_or_unknown_share_is_not_returned_for_copy(self):
        for state in ('pending', 'unknown', 'waiting_files', 'needs_review'):
            self.share['state'] = state
            result = self.call()
            self.assertEqual(result['state'], state)
            self.assertTrue(result['reason'])
            self.assertFalse(result.get('url'))

    def test_service_switch_during_remote_read_invalidates_link(self):
        def change(*_args, **_kwargs):
            self.credentials = lambda: ('http://other', 'other')
            return self.share
        self.client.own_share = change
        self.assertFalse(self.call().get('url'))

    def test_root_and_invalid_paths_do_not_call_the_share_endpoint(self):
        for path in ('/', '/shows/../secret', '/shows\\secret', 'relative', '/shows\x00'):
            result = self.core.permanent(self.service, 'q', 'quark', path, 'root')
            self.assertFalse(result.get('url'))
        self.assertEqual(self.calls, [])


class PermanentQuarkTests(fixtures.ShareBridgeTests):
    def setUp(self):
        super().setUp()
        self.expired_type = 1
        self.history = []

    def request(self, method, url, params=None, json=None, **kwargs):
        endpoint = url.rsplit('/1/clouddrive/', 1)[-1]
        if endpoint == 'share/mypage/detail':
            rows = self.history if str(params['_page']) == '1' else []
            return fixtures.Reply({'code': 0, 'data': {'list': copy.deepcopy(rows)},
                                   'metadata': {'_total': len(self.history)}})
        reply = super().request(method, url, params=params, json=json, **kwargs)
        if endpoint == 'share/sharepage/token' and self.expired_type is not None:
            reply.body['data']['expired_type'] = self.expired_type
        return reply

    def test_permanent_is_verified_from_current_token_response(self):
        response, status = self.call(require_permanent=True, expected_folder_id='root')
        self.assertEqual(status, 200)
        self.assertEqual(response['data']['state'], 'available')
        self.assertIs(response['data']['permanent'], True)
        self.assertEqual(response['data']['folder_id'], 'root')
        self.assertEqual(self.writes[0]['expired_type'], 1)

    def test_temporary_or_unknown_expiry_is_never_labeled_permanent(self):
        for value in (None, 2, 3, 4):
            self.expired_type = value
            response, _ = self.call(share_url='https://pan.quark.cn/s/mine', require_permanent=True)
            self.assertNotEqual(response['data']['state'], 'available')
            self.assertFalse(response['data'].get('url'))
        self.assertEqual(self.writes, [])

    def test_reuses_preexisting_permanent_share_outside_local_journal(self):
        self.history = [{'share_id': 'existing', 'share_url': 'https://pan.quark.cn/s/mine',
                         'expired_type': 1, 'file_num': 15,
                         'first_file': {'fid': 'first-descendant'}}]
        self.assertEqual(self.call(require_permanent=True)[0]['data']['state'], 'available')
        self.assertEqual(self.writes, [])

    def test_destination_id_change_cannot_create_a_share_for_another_folder(self):
        payload, _ = self.call(require_permanent=True, expected_folder_id='obsolete')
        self.assertEqual(payload['data']['state'], 'needs_review')
        self.assertEqual(self.writes, [])

    def test_history_failure_does_not_create_a_duplicate_share(self):
        original = self.request
        def request(method, url, **kwargs):
            if url.endswith('/share/mypage/detail'):
                raise TimeoutError('private')
            return original(method, url, **kwargs)
        self.adapter._send_request = request
        self.assertFalse(self.call(require_permanent=True)[0]['data'].get('url'))
        self.assertEqual(self.writes, [])

    def test_created_link_is_rechecked_and_never_recreated_when_expiry_is_unconfirmed(self):
        self.expired_type = None
        self.assertFalse(self.call(require_permanent=True)[0]['data'].get('url'))
        self.expired_type = 1
        self.assertEqual(self.call(require_permanent=True)[0]['data']['state'], 'available')
        self.assertEqual(len(self.writes), 1)

    def test_pending_known_task_resumes_even_if_share_history_later_fails(self):
        original = self.request
        pending = True
        def request(method, url, **kwargs):
            if url.endswith('/task') and pending:
                return fixtures.Reply({'code': 0, 'data': {'status': 0}})
            if url.endswith('/share/mypage/detail') and not pending:
                raise TimeoutError('history temporarily unavailable')
            return original(method, url, **kwargs)
        self.adapter._send_request = request
        self.assertEqual(self.call(require_permanent=True)[0]['data']['state'], 'pending')
        pending = False
        self.assertEqual(self.call(require_permanent=True)[0]['data']['state'], 'available')
        self.assertEqual(len(self.writes), 1)

    def test_unknown_create_is_not_replayed_and_can_reconcile_from_current_history(self):
        self.fail_create = True
        self.assertEqual(self.call(require_permanent=True)[0]['data']['state'], 'unknown')
        self.fail_create = False
        self.assertEqual(self.call(require_permanent=True)[0]['data']['state'], 'unknown')
        self.history = [{'share_id': 'found-after-timeout', 'expired_type': 1}]
        self.assertEqual(self.call(require_permanent=True)[0]['data']['state'], 'available')
        self.assertEqual(len(self.writes), 1)

    def test_unbounded_or_malformed_share_history_never_allows_creation(self):
        from integrations import cas_share_bridge as bridge
        from unittest.mock import patch
        for history in ([{'bad': 'row'}], [{'share_id': 'sid', 'expired_type': 2}] * 2):
            with self.subTest(history=history), patch.object(bridge, 'MAX_SHARE_RECORDS', 1):
                self.history = history
                self.assertFalse(self.call(require_permanent=True)[0]['data'].get('url'))
        self.assertEqual(self.writes, [])


class PermanentBaiduTests(fixtures.BaiduShareBridgeTests):
    def test_catalog_baidu_path_identifier_resolves_to_numeric_share_root(self):
        self.records = [{'shareId': 7, 'fsIds': [42], 'expiredType': 1}]
        payload, status = self.call(require_permanent=True, expected_folder_id='/shows')
        self.assertEqual(status, 200)
        self.assertEqual(payload['data']['state'], 'available')
        self.assertEqual(payload['data']['folder_id'], '/shows')
        self.assertTrue(payload['data']['permanent'])
        self.assertEqual(self.writes, [])

    def setUp(self):
        super().setUp()
        self.records = []

    def request(self, method, url, params=None, data=None):
        if url.endswith('/share/surlinfoinrecord'):
            return fixtures.Reply({'errno': 0, 'shorturl': 'https://pan.baidu.com/s/1mine', 'pwd': 'abcd'})
        reply = super().request(method, url, params=params, data=data)
        if url.endswith('/share/set'):
            self.records = [{'shareId': 7, 'fsIds': [42], 'expiredType': 1,
                             'shortlink': 'https://pan.baidu.com/s/1mine'}]
        return reply

    def test_permanent_creation_is_verified_against_own_record(self):
        payload, _ = self.call(require_permanent=True, expected_folder_id='42')
        self.assertEqual(payload['data']['state'], 'available')
        self.assertIs(payload['data']['permanent'], True)
        self.assertEqual(self.writes[0][0]['period'], '0')

    def test_existing_permanent_share_and_passcode_are_reused_without_mutation(self):
        self.records = [{'shareId': 7, 'fsIds': [42], 'expiredType': 1,
                         'shortlink': 'https://pan.baidu.com/s/1mine'}]
        payload, _ = self.call(require_permanent=True)
        self.assertEqual(payload['data']['state'], 'available')
        self.assertIn('pwd=abcd', payload['data']['url'])
        self.assertEqual(self.writes, [])

    def test_owned_temporary_share_is_not_permanent_even_if_accessible(self):
        for expiry in (None, 0, -1):
            row = {'shareId': 7, 'fsIds': [42]}
            if expiry is not None:
                row['expiredType'] = expiry
            self.records = [row]
            payload, _ = self.call(share_url='https://pan.baidu.com/s/1mine?pwd=abcd',
                                   require_permanent=True)
            self.assertFalse(payload['data'].get('url'))
        self.assertEqual(self.writes, [])
