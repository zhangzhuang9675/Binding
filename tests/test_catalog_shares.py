"""Permanent catalog links require current, exact folder ownership and expiry evidence."""
import copy
import hashlib
import json
import types
import unittest
from contextlib import closing
from unittest.mock import patch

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

    def test_existing_share_with_numeric_root_from_quark_adapter(self):
        self.history = [{'share_id': 'existing', 'expired_type': 1}]
        self.adapter.extract_url = lambda url: ('mine', '', 0, [])
        response, _ = self.call(require_permanent=True, existing_only=True, expected_folder_id='root')
        self.assertEqual(response['data']['state'], 'available')
        self.assertIs(response['data']['permanent'], True)
        self.assertEqual(self.writes, [])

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

    def test_folder_hint_prioritizes_the_matching_history_read(self):
        self.history = [{'share_id': 'unrelated'}, {'share_id': 'likely', 'first_fid': 'root'}]
        looked_up = []
        original = self.request
        def request(method, url, **kwargs):
            if url.endswith('/share/password'):
                looked_up.append(kwargs['json']['share_id'])
            return original(method, url, **kwargs)
        self.adapter._send_request = request
        response, _ = self.call(require_permanent=True, existing_only=True)
        self.assertEqual(response['data']['state'], 'available')
        self.assertEqual(looked_up, ['likely'])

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

    def test_missing_expiry_on_repeated_reads_does_not_authorize_another_create(self):
        self.expired_type = None
        for _ in range(3):
            self.assertFalse(self.call(require_permanent=True)[0]['data'].get('url'))
        self.assertEqual(len(self.writes), 1)

    def test_unknown_expiry_on_existing_history_candidate_blocks_new_creation(self):
        self.expired_type = None
        self.history = [{'share_id': 'existing', 'expired_type': 1}]
        result, _ = self.call(require_permanent=True)
        self.assertEqual(result['data']['reason_code'], 'share_lookup_unavailable')
        self.assertEqual(self.writes, [])

    def test_incomplete_public_root_evidence_cannot_authorize_new_creation(self):
        self.history = [{'share_id': 'existing', 'expired_type': 1}]
        original = self.request
        def request(method, url, **kwargs):
            response = original(method, url, **kwargs)
            if url.endswith('/share/sharepage/detail'):
                response.body['data'].pop('is_owner', None)
            return response
        self.adapter._send_request = request
        result, _ = self.call(require_permanent=True)
        self.assertFalse(result['data'].get('url'))
        self.assertEqual(self.writes, [])

    def test_empty_history_page_with_nonzero_total_cannot_authorize_creation(self):
        original = self.request
        def request(method, url, **kwargs):
            response = original(method, url, **kwargs)
            if url.endswith('/share/mypage/detail'):
                response.body['metadata']['_total'] = 1
            return response
        self.adapter._send_request = request
        result, _ = self.call(require_permanent=True)
        self.assertEqual(result['data'].get('reason_code'), 'share_history_incomplete')
        self.assertEqual(self.writes, [])

    def test_changing_history_total_cannot_authorize_creation(self):
        self.history = [{'share_id': 'temporary', 'expired_type': 2}]
        original = self.request
        def request(method, url, **kwargs):
            response = original(method, url, **kwargs)
            if url.endswith('/share/mypage/detail') and str(kwargs['params']['_page']) != '1':
                response.body['metadata']['_total'] = 2
            return response
        self.adapter._send_request = request
        result, _ = self.call(require_permanent=True)
        self.assertEqual(result['data'].get('reason_code'), 'share_history_incomplete')
        self.assertEqual(self.writes, [])

    def test_complete_temporary_history_allows_one_creation(self):
        self.history = [{'share_id': 'temporary', 'expired_type': 2}]
        result, _ = self.call(require_permanent=True)
        self.assertEqual(result['data']['state'], 'available')
        self.assertEqual(len(self.writes), 1)

    def test_page_limit_still_blocks_creation_after_matching_total(self):
        from integrations import cas_share_bridge as bridge
        self.history = [{'share_id': 'temporary', 'expired_type': 2}]
        with patch.object(bridge, 'MAX_REQUESTS', 1):
            result, _ = self.call(require_permanent=True)
        self.assertEqual(result['data'].get('reason_code'), 'share_history_incomplete')
        self.assertEqual(self.writes, [])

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

    def test_rejected_quark_task_reports_reason_and_can_recover_from_history(self):
        self.seed_record({'state': 'pending', 'task_id': 'rejected'})
        original = self.request
        polls = []
        def request(method, url, **kwargs):
            if url.endswith('/task'):
                polls.append(True)
                return fixtures.Reply({'code': 41026, 'data': {'status': 3}})
            return original(method, url, **kwargs)
        self.adapter._send_request = request
        for _ in range(2):
            result, _ = self.call(require_permanent=True)
            self.assertEqual(result['data']['reason_code'], 'no_shareable_files')
        self.history = [{'share_id': 'existing', 'expired_type': 1}]
        self.assertEqual(self.call(require_permanent=True, existing_only=True)[0]['data']['state'], 'available')
        self.assertEqual(polls, [True])
        self.assertEqual(self.writes, [])

    def test_unknown_create_is_not_replayed_and_can_reconcile_from_current_history(self):
        self.fail_create = True
        self.assertEqual(self.call(require_permanent=True)[0]['data']['state'], 'unknown')
        self.fail_create = False
        self.assertEqual(self.call(require_permanent=True)[0]['data']['state'], 'unknown')
        self.history = [{'share_id': 'found-after-timeout', 'expired_type': 1}]
        self.assertEqual(self.call(require_permanent=True)[0]['data']['state'], 'available')
        self.assertEqual(len(self.writes), 1)

    def seed_record(self, record):
        from integrations import cas_share_bridge as bridge
        target = json.dumps(['q', 'quark', '/shows', 'root'], separators=(',', ':'))
        with closing(bridge._journal(self.env)) as db:
            bridge._save(db, target, record)

    def test_cached_temporary_link_does_not_hide_an_existing_permanent_share(self):
        from integrations import cas_share_bridge as bridge
        self.seed_record({'state': 'created', 'url': 'https://pan.quark.cn/s/temporary'})
        self.history = [{'share_id': 'existing', 'expired_type': 1}]
        def owned(_adapter, _fid, url):
            return {'permanent': not url.endswith('/temporary'), 'temporary': url.endswith('/temporary')}
        with patch.object(bridge, '_owned_quark', side_effect=owned):
            result, _ = self.call(require_permanent=True)
        self.assertEqual(result['data']['state'], 'available')
        self.assertIn('/mine', result['data']['url'])
        self.assertEqual(self.writes, [])

    def test_cached_cancelled_link_searches_history_before_creating(self):
        from integrations import cas_share_bridge as bridge
        from integrations.cas_followup_bridge import _RemoteError
        self.seed_record({'state': 'created', 'url': 'https://pan.quark.cn/s/cancelled'})
        self.history = [{'share_id': 'existing', 'expired_type': 1}]
        def owned(_adapter, _fid, url):
            if url.endswith('/cancelled'):
                raise _RemoteError(invalid=True)
            return {'permanent': True}
        with patch.object(bridge, '_owned_quark', side_effect=owned):
            result, _ = self.call(require_permanent=True)
        self.assertEqual(result['data']['state'], 'available')
        self.assertEqual(self.writes, [])

    def test_temporary_cached_share_can_be_replaced_only_after_complete_history(self):
        from integrations import cas_share_bridge as bridge
        self.seed_record({'state': 'created', 'url': 'https://pan.quark.cn/s/temporary'})
        def owned(_adapter, _fid, url):
            return {'permanent': not url.endswith('/temporary'), 'temporary': url.endswith('/temporary')}
        with patch.object(bridge, '_owned_quark', side_effect=owned):
            first, _ = self.call(require_permanent=True)
            second, _ = self.call(require_permanent=True)
        self.assertEqual(first['data']['state'], 'available')
        self.assertEqual(second['data']['state'], 'available')
        self.assertEqual(len(self.writes), 1)

    def test_cached_link_timeout_and_incomplete_history_never_allow_creation(self):
        from integrations import cas_share_bridge as bridge
        self.seed_record({'state': 'created', 'url': 'https://pan.quark.cn/s/uncertain'})
        with patch.object(bridge, '_owned_quark', side_effect=TimeoutError('private')):
            result, _ = self.call(require_permanent=True)
        self.assertFalse(result['data'].get('url'))
        self.assertEqual(self.writes, [])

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
            sid = str(params['shareid'])
            if params.get('sign') != hashlib.md5((sid + '_sharesurlinfo!@#').encode()).hexdigest():
                return fixtures.Reply({'errno': 2})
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

    def test_baidu_bare_short_code_does_not_shadow_complete_record_link(self):
        self.records = [{'shareId': 7, 'fsIds': [42], 'expiredType': 1,
                         'shortlink': 'https://pan.baidu.com/s/1mine'}]
        original = self.request
        def request(method, url, **kwargs):
            response = original(method, url, **kwargs)
            if url.endswith('/share/surlinfoinrecord'):
                response.body['shorturl'] = 'bare-short-code'
            return response
        self.adapter._request = request
        result, _ = self.call(require_permanent=True)
        self.assertEqual(result['data']['state'], 'available')
        self.assertIn('/1mine?pwd=abcd', result['data']['url'])
        self.assertEqual(self.writes, [])

    def test_current_baidu_locals_json_page_can_prove_exact_root(self):
        self.records = [{'shareId': 7, 'fsIds': [42], 'expiredType': 1,
                         'shortlink': 'https://pan.baidu.com/s/1mine'}]
        self.adapter._api_shared_paths = lambda *_: {}
        original = self.request
        page = ('<script type="application/json" id="locals-data">'
                + json.dumps({'shareid': 7, 'file_list': [self.root], 'errno': 0}) + '</script>')
        def request(method, url, **kwargs):
            if '/s/1mine' in url:
                return types.SimpleNamespace(text=page)
            return original(method, url, **kwargs)
        self.adapter._request = request
        result, _ = self.call(require_permanent=True)
        self.assertEqual(result['data']['state'], 'available')
        self.assertEqual(self.writes, [])

    def test_missing_baidu_record_expiry_does_not_authorize_duplicate_creation(self):
        self.records = [{'shareId': 7, 'fsIds': [42],
                         'shortlink': 'https://pan.baidu.com/s/1mine'}]
        for _ in range(2):
            result, _ = self.call(require_permanent=True)
            self.assertEqual(result['data']['reason_code'], 'share_lookup_unavailable')
        self.assertEqual(self.writes, [])

    def test_missing_or_malformed_baidu_folder_ids_cannot_authorize_creation(self):
        for ids in (None, '42', [], [None], [True]):
            with self.subTest(ids=ids):
                row = {'shareId': 7, 'expiredType': 1}
                if ids is not None:
                    row['fsIds'] = ids
                self.records = [row]
                result, _ = self.call(require_permanent=True)
                self.assertEqual(result['data'].get('reason_code'), 'share_history_incomplete')
                self.assertEqual(self.writes, [])

    def test_valid_baidu_share_for_another_folder_does_not_block_creation(self):
        self.records = [{'shareId': 9, 'fsIds': [99], 'expiredType': 1}]
        result, _ = self.call(require_permanent=True)
        self.assertEqual(result['data']['state'], 'available')
        self.assertEqual(len(self.writes), 1)

    def test_missing_baidu_expiry_after_creation_is_never_recreated(self):
        self.assertEqual(self.call(require_permanent=True)[0]['data']['state'], 'available')
        del self.records[0]['expiredType']
        for _ in range(2):
            self.assertFalse(self.call(require_permanent=True)[0]['data'].get('url'))
        self.assertEqual(len(self.writes), 1)

    def test_failed_old_candidate_does_not_hide_a_later_verified_permanent_share(self):
        self.records = [{'shareId': 8, 'fsIds': [42], 'expiredType': 1},
                        {'shareId': 7, 'fsIds': [42], 'expiredType': 1}]
        original = self.request
        def request(method, url, **kwargs):
            if url.endswith('/share/surlinfoinrecord') and kwargs['params']['shareid'] == '8':
                raise TimeoutError('private')
            return original(method, url, **kwargs)
        self.adapter._request = request
        result, _ = self.call(require_permanent=True)
        self.assertEqual(result['data']['state'], 'available')
        self.assertEqual(self.writes, [])

    def test_failed_candidate_with_no_verified_alternative_never_allows_creation(self):
        self.records = [{'shareId': 7, 'fsIds': [42], 'expiredType': 1}]
        original = self.request
        def request(method, url, **kwargs):
            if url.endswith('/share/surlinfoinrecord'):
                return fixtures.Reply({'errno': 2})
            return original(method, url, **kwargs)
        self.adapter._request = request
        result, _ = self.call(require_permanent=True)
        self.assertFalse(result['data'].get('url'))
        self.assertEqual(result['data']['reason_code'], 'share_lookup_unavailable')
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
