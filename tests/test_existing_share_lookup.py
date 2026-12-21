"""Preview lookup may reuse exact permanent shares, never create a new one."""
import json
import os
import sys
import types
import unittest
from contextlib import closing
from unittest.mock import patch

from film_share.cas_client import CasClient, CasError, UnknownOutcome
from film_share.own_shares import OwnShares
from film_share.remote_library import service_identity
from integrations import cas_share_bridge as bridge
from tests import test_catalog_shares as fixtures
from tests import test_cas_bridge as capability_fixtures


class ExistingShareBridgeTests(unittest.TestCase):
    def fixture(self, drive):
        fixture = (fixtures.PermanentQuarkTests if drive == 'quark' else fixtures.PermanentBaiduTests)()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.history = []
        fixture.records = []
        return fixture

    @staticmethod
    def seed_history(fixture, drive):
        if drive == 'quark':
            fixture.history = [{'share_id': 'existing', 'expired_type': 1}]
        else:
            fixture.records = [{'shareId': 7, 'fsIds': [42], 'expiredType': 1,
                                'shortlink': 'https://pan.baidu.com/s/1mine'}]

    @staticmethod
    def seed_record(fixture, drive, record):
        target = json.dumps(['q' if drive == 'quark' else 'b', drive, '/shows',
                             'root' if drive == 'quark' else '42'], separators=(',', ':'))
        with closing(bridge._journal(fixture.env)) as db:
            bridge._save(db, target, record)

    def call(self, fixture, **changes):
        with patch.object(bridge, '_reserve', side_effect=AssertionError('lookup must not reserve')) as reserve, \
                patch.object(bridge, '_create', side_effect=AssertionError('lookup must not create')) as create:
            result, status = fixture.call(require_permanent=True, existing_only=True, **changes)
        self.assertEqual(status, 200)
        self.assertEqual(fixture.writes, [])
        reserve.assert_not_called()
        create.assert_not_called()
        return result['data']

    def test_missing_share_reports_not_shared_without_reservation_or_creation(self):
        for drive in ('quark', 'baidu'):
            with self.subTest(drive=drive):
                result = self.call(self.fixture(drive))
                self.assertEqual(result['state'], 'not_shared')
                self.assertEqual(result['reason_code'], 'no_existing_permanent_share')
                self.assertNotIn('url', result)

    def test_existing_history_is_verified_and_reused_without_writes(self):
        for drive in ('quark', 'baidu'):
            with self.subTest(drive=drive):
                fixture = self.fixture(drive)
                self.seed_history(fixture, drive)
                result = self.call(fixture)
                self.assertEqual(result['state'], 'available')
                self.assertIs(result['permanent'], True)
                self.assertIs(result['owned'], True)
                self.assertIn('/s/', result['url'])

    def test_journal_result_reuses_fresh_proof_without_reading_history(self):
        for drive in ('quark', 'baidu'):
            with self.subTest(drive=drive):
                fixture = self.fixture(drive)
                self.seed_history(fixture, drive)
                self.assertEqual(self.call(fixture)['state'], 'available')
                with patch.object(bridge, '_existing_permanent', side_effect=AssertionError('known result should verify directly')):
                    self.assertEqual(self.call(fixture)['state'], 'available')

    def test_temporary_and_definitively_invalid_journal_links_never_trigger_replacement(self):
        for drive in ('quark', 'baidu'):
            for invalid in (False, True):
                with self.subTest(drive=drive, invalid=invalid):
                    fixture = self.fixture(drive)
                    url = 'https://' + ('pan.quark.cn/s/old' if drive == 'quark' else 'pan.baidu.com/s/1old')
                    self.seed_record(fixture, drive, {'state': 'created', 'url': url})
                    kwargs = {'side_effect': bridge._RemoteError(invalid=True)} if invalid else {
                        'return_value': {'permanent': False, 'temporary': True}}
                    with patch.object(bridge, '_owned_' + drive, **kwargs):
                        result = self.call(fixture)
                    self.assertEqual(result['state'], 'not_shared')

    def test_unknown_journal_outcome_is_preserved_when_no_share_can_be_found(self):
        for drive in ('quark', 'baidu'):
            with self.subTest(drive=drive):
                fixture = self.fixture(drive)
                self.seed_record(fixture, drive, {'state': 'unknown'})
                self.assertEqual(self.call(fixture)['state'], 'unknown')

    def test_unreadable_or_incomplete_history_does_not_claim_no_share(self):
        for drive in ('quark', 'baidu'):
            for reason in ('share_history_incomplete', 'share_history_unavailable', 'share_lookup_unavailable'):
                with self.subTest(drive=drive, reason=reason):
                    fixture = self.fixture(drive)
                    with patch.object(bridge, '_existing_permanent', side_effect=bridge._ShareReadError(reason)):
                        result = self.call(fixture)
                    self.assertEqual(result['state'], 'unavailable')
                    self.assertEqual(result['reason_code'], reason)

    def test_pending_known_quark_task_is_only_read_back(self):
        fixture = self.fixture('quark')
        self.seed_record(fixture, 'quark', {'state': 'pending', 'task_id': 'known-task'})
        self.assertEqual(self.call(fixture)['state'], 'available')

    def test_wrong_folder_and_cookie_change_reject_existing_result(self):
        for drive in ('quark', 'baidu'):
            with self.subTest(drive=drive):
                fixture = self.fixture(drive)
                self.seed_history(fixture, drive)
                self.assertEqual(self.call(fixture, expected_folder_id='wrong')['state'], 'needs_review')
                original = getattr(bridge, '_owned_' + drive)
                def change(*args):
                    result = original(*args)
                    fixture.adapter.cookie = 'changed-cookie'
                    return result
                with patch.object(bridge, '_owned_' + drive, side_effect=change):
                    self.assertEqual(self.call(fixture)['state'], 'needs_review')

    def test_lookup_mode_rejects_non_boolean_or_non_permanent_requests(self):
        fixture = self.fixture('quark')
        for changes in ({'existing_only': 1, 'require_permanent': True},
                        {'existing_only': 'true', 'require_permanent': True}, {'existing_only': True}):
            with self.subTest(changes=changes):
                result, status = fixture.call(**changes)
                self.assertEqual(status, 400)
                self.assertFalse(result['success'])
        self.assertEqual(fixture.writes, [])

    def test_default_explicit_creation_is_retained(self):
        for drive in ('quark', 'baidu'):
            with self.subTest(drive=drive):
                fixture = self.fixture(drive)
                result, status = fixture.call(require_permanent=True)
                self.assertEqual(status, 200)
                self.assertEqual(result['data']['state'], 'available')
                self.assertEqual(len(fixture.writes), 1)


class ExistingShareClientTests(unittest.TestCase):
    def client(self, supported):
        self.calls = []
        def transport(method, path, body):
            self.calls.append((method, path, body))
            data = {'owned_shares': True, 'existing_share_lookup': supported} if method == 'GET' else {
                'state': 'not_shared', 'reason_code': 'no_existing_permanent_share'}
            return 200, json.dumps({'success': True, 'data': data}).encode()
        return CasClient('http://fixture', 'fixture', transport=transport)

    def test_legacy_engine_is_refused_before_post_and_current_engine_gets_explicit_flag(self):
        for supported in (False, None):
            client = self.client(supported)
            with self.assertRaisesRegex(CasError, '只读'):
                client.own_share('q', '/shows', require_permanent=True, expected_folder_id='root', existing_only=True)
            self.assertEqual([call[0] for call in self.calls], ['GET'])
        client = self.client(True)
        result = client.own_share('q', '/shows', require_permanent=True, expected_folder_id='root', existing_only=True)
        self.assertEqual(result['state'], 'not_shared')
        self.assertEqual(self.calls[-1][2], {'account_name': 'q', 'savepath': '/shows', 'share_url': '',
            'require_permanent': True, 'expected_folder_id': 'root', 'existing_only': True})

    def test_default_client_body_omits_new_flag_and_invalid_lookup_is_not_sent(self):
        client = self.client(True)
        client.own_share('q', '/shows')
        self.assertNotIn('existing_only', self.calls[-1][2])
        for changes in ({'existing_only': 1, 'require_permanent': True}, {'existing_only': True}):
            before = len(self.calls)
            with self.assertRaises(ValueError):
                client.own_share('q', '/shows', **changes)
            self.assertEqual(len(self.calls), before)

    def test_legacy_engine_without_share_bridge_explains_readonly_requirement(self):
        calls = []
        def transport(method, path, body):
            calls.append(method)
            return 200, b'{"success":true,"data":{}}'
        client = CasClient('http://fixture', 'fixture', transport=transport)
        with self.assertRaisesRegex(CasError, '只读'):
            client.own_share('q', '/shows', require_permanent=True, existing_only=True)
        self.assertEqual(calls, ['GET'])

    def test_lookup_timeout_is_a_failed_read_and_is_not_replayed_or_reported_as_creation(self):
        for invalid_response in (False, True):
            calls = []
            def transport(method, path, body):
                calls.append(method)
                if method == 'GET':
                    return 200, b'{"success":true,"data":{"owned_shares":true,"existing_share_lookup":true}}'
                if invalid_response:
                    return 200, b'{"success":false}'
                raise TimeoutError('private')
            client = CasClient('http://fixture', 'fixture', transport=transport)
            with self.assertRaises(CasError) as caught:
                client.own_share('q', '/shows', require_permanent=True, existing_only=True)
            self.assertNotIsInstance(caught.exception, UnknownOutcome)
            self.assertNotIn('private', str(caught.exception))
            self.assertEqual(calls, ['GET', 'POST'])

    def test_own_share_wrapper_maps_missing_result_and_keeps_exact_identity_checks(self):
        credentials = lambda: ('http://fixture', 'fixture')
        service = service_identity(*credentials())
        client = types.SimpleNamespace(own_share=lambda *a, **kw: {'state': 'not_shared'})
        own = OwnShares(None, credentials, client_factory=lambda *_: client)
        result = own.permanent(service, 'q', 'quark', '/shows', 'root', existing_only=True)
        self.assertEqual(result['state'], 'not_shared')
        self.assertIn('没有已有永久分享链接', result['reason'])
        good = {'state': 'available', 'owned': True, 'permanent': True, 'folder_id': 'root',
                'account_name': 'q', 'drive_type': 'quark', 'savepath': '/shows',
                'url': 'https://pan.quark.cn/s/mine'}
        for changes in ({}, {'folder_id': 'other'}, {'account_name': 'other'}, {'permanent': False}):
            calls = []
            def read(*args, **kwargs):
                calls.append(kwargs)
                return {**good, **changes}
            client.own_share = read
            result = own.permanent(service, 'q', 'quark', '/shows', 'root', existing_only=True)
            self.assertEqual(result['state'] == 'verified', not changes)
            self.assertIs(calls[0]['existing_only'], True)

    def test_wrapper_unsupported_engine_message_is_clear_and_does_not_replay(self):
        credentials = lambda: ('http://fixture', 'fixture')
        client = self.client(False)
        own = OwnShares(None, credentials, client_factory=lambda *_: client)
        result = own.permanent(service_identity(*credentials()), 'q', 'quark', '/shows', 'root', existing_only=True)
        self.assertEqual(result['state'], 'unavailable')
        self.assertIn('不支持只读查询', result['reason'])
        self.assertEqual(len(self.calls), 1)

    def test_capability_is_advertised_only_with_owned_share_bridge(self):
        for enabled in ('0', '1'):
            fixture = capability_fixtures.BridgeTests()
            app = capability_fixtures.FakeApp()
            with patch.dict(os.environ, {'BINDING_FOLLOWUP_BRIDGE': enabled}), patch.dict(sys.modules, {
                    'flask': types.SimpleNamespace(jsonify=lambda value: value, request=None)}):
                capability_fixtures.bridge.register_routes(app, fixture.env(None))
                result, status = app.routes['/api/binding/capabilities']()
            self.assertEqual(status, 200)
            self.assertIs(result['data']['existing_share_lookup'], enabled == '1')
            self.assertIs(result['data']['permanent_share_files'], enabled == '1')


if __name__ == '__main__':
    unittest.main()
