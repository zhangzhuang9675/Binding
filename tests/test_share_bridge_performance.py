"""A permanent-share request reuses its own current proof, never another request's."""
import json
import unittest
from unittest.mock import patch

from integrations import cas_share_bridge as bridge
from film_share.cas_client import CasClient, CasError
from film_share.own_shares import OwnShares
from film_share.remote_library import service_identity
from tests import test_catalog_shares as fixtures


class ShareBridgePerformanceTests(unittest.TestCase):
    def test_notification_reads_permanent_share_files_through_client_and_bridge(self):
        for drive, account in [('quark', 'q'), ('baidu', 'b')]:
            with self.subTest(drive=drive):
                fixture = self.fixture(drive)
                self.seed_existing_history(fixture, drive)
                credentials = ('http://fixture', 'fixture')

                def transport(method, path, body):
                    if method == 'GET':
                        return 200, b'{"success":true,"data":{"owned_shares":true,"permanent_share_files":true}}'
                    self.assertEqual(path, '/api/binding/owned-share')
                    payload, status = bridge.share_response(fixture.env, body)
                    return status, json.dumps(payload).encode()

                client = CasClient(*credentials, transport=transport)
                client.followup_snapshot = lambda *_: {
                    'account_name': account, 'drive_type': drive, 'complete': True,
                    'files': [{'fid': '3', 'name': 'S01E03.mkv', 'path': '/shows/S01E03.mkv', 'size': 123}]}
                own = OwnShares(None, lambda: credentials, client_factory=lambda *_: client)
                result = own.ensure(service_identity(*credentials), account, drive, '/shows', [3], 1)
                self.assertEqual(result['state'], 'verified')
                self.assertEqual(fixture.writes, [])

    def test_old_engine_cannot_receive_a_notification_share_write(self):
        def transport(method, path, body):
            self.assertEqual(method, 'GET')
            return 200, b'{"success":true,"data":{"owned_shares":true}}'
        with self.assertRaises(CasError):
            CasClient('http://fixture', 'fixture', transport=transport).own_share(
                'q', '/shows', require_permanent=True, include_files=True)

    def test_baidu_notification_preserves_relative_subfolders_and_rejects_missing_public_root(self):
        fixture = self.fixture('baidu')
        self.seed_existing_history(fixture, 'baidu')
        def listing(path, uk, sid, page, size):
            self.assertEqual((uk, sid), (8, 7))
            if path == '/shows':
                entry = {'path': '/shows/S01', 'server_filename': 'S01', 'fs_id': 44, 'isdir': 1}
            else:
                self.assertEqual(path, '/shows/S01')
                entry = {**fixture.file, 'path': '/shows/S01/S01E03.mkv'}
            return {'errno': 0, 'list': [entry] if page == 1 else []}
        fixture.adapter._api_list_shared_paths = listing
        options = dict(require_permanent=True, existing_only=True, include_files=True, expected_folder_id='/shows')
        result, _ = fixture.call(**options)
        self.assertEqual(result['data']['files'][0]['path'], 'S01/S01E03.mkv')
        fixture.adapter._api_shared_paths = lambda *_: {
            'shareid': 7, 'uk': 8, 'file_list': [{'fs_id': 42, 'isdir': 1}]}
        result, _ = fixture.call(**options)
        self.assertEqual(result['data']['state'], 'unavailable')
        self.assertNotIn('url', result['data'])
        self.assertEqual(fixture.writes, [])

    def test_incomplete_listing_never_publishes_a_permanent_link_or_recreates_it(self):
        for drive in ('quark', 'baidu'):
            with self.subTest(drive=drive):
                fixture = self.fixture(drive)
                with patch.object(bridge._Listing, 'directory', side_effect=TimeoutError):
                    catalog, _ = fixture.call(require_permanent=True)
                    self.assertEqual(catalog['data']['state'], 'available')
                    result, _ = fixture.call(require_permanent=True, include_files=True)
                    self.assertEqual(result['data']['state'], 'unavailable')
                    self.assertNotIn('url', result['data'])
                result, _ = fixture.call(require_permanent=True, include_files=True)
                self.assertEqual(result['data']['files'][0]['path'], 'S01E03.mkv')
                self.assertEqual(len(fixture.writes), 1)

    def fixture(self, drive):
        fixture = (fixtures.PermanentQuarkTests if drive == 'quark'
                   else fixtures.PermanentBaiduTests)()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        return fixture

    def owned(self, drive):
        return '_owned_' + drive

    def seed_existing_history(self, fixture, drive):
        if drive == 'quark':
            fixture.history = [{'share_id': 'existing', 'expired_type': 1}]
        else:
            fixture.records = [{'shareId': 7, 'fsIds': [42], 'expiredType': 1,
                                'shortlink': 'https://pan.baidu.com/s/1mine'}]

    def test_cached_permanent_share_verifies_current_ownership_once(self):
        for drive in ('quark', 'baidu'):
            with self.subTest(drive=drive):
                fixture = self.fixture(drive)
                self.assertEqual(fixture.call(require_permanent=True)[0]['data']['state'], 'available')
                with patch.object(bridge, self.owned(drive), wraps=getattr(bridge, self.owned(drive))) as verify:
                    result, _ = fixture.call(require_permanent=True)
                self.assertEqual(result['data']['state'], 'available')
                self.assertEqual(verify.call_count, 1)
                self.assertEqual(len(fixture.writes), 1)

    def test_history_candidate_verifies_current_ownership_once_without_creation(self):
        for drive in ('quark', 'baidu'):
            with self.subTest(drive=drive):
                fixture = self.fixture(drive)
                self.seed_existing_history(fixture, drive)
                with patch.object(bridge, self.owned(drive), wraps=getattr(bridge, self.owned(drive))) as verify:
                    result, _ = fixture.call(require_permanent=True)
                self.assertEqual(result['data']['state'], 'available')
                self.assertEqual(verify.call_count, 1)
                self.assertEqual(fixture.writes, [])

    def test_separate_requests_each_get_a_fresh_proof(self):
        for drive in ('quark', 'baidu'):
            with self.subTest(drive=drive):
                fixture = self.fixture(drive)
                fixture.call(require_permanent=True)
                with patch.object(bridge, self.owned(drive), wraps=getattr(bridge, self.owned(drive))) as verify:
                    for _ in range(2):
                        self.assertEqual(fixture.call(require_permanent=True)[0]['data']['state'], 'available')
                self.assertEqual(verify.call_count, 2)
                self.assertEqual(len(fixture.writes), 1)

    def test_new_share_creation_still_requires_live_ownership_verification(self):
        for drive in ('quark', 'baidu'):
            with self.subTest(drive=drive):
                fixture = self.fixture(drive)
                with patch.object(bridge, self.owned(drive), wraps=getattr(bridge, self.owned(drive))) as verify:
                    result, _ = fixture.call(require_permanent=True)
                self.assertEqual(result['data']['state'], 'available')
                self.assertEqual(verify.call_count, 1)
                self.assertEqual(len(fixture.writes), 1)

    def test_cookie_change_after_cached_proof_invalidates_response(self):
        for drive in ('quark', 'baidu'):
            with self.subTest(drive=drive):
                fixture = self.fixture(drive)
                fixture.call(require_permanent=True)
                original = getattr(bridge, self.owned(drive))

                def change(*args):
                    proof = original(*args)
                    fixture.adapter.cookie = 'changed-account-cookie'
                    return proof

                with patch.object(bridge, self.owned(drive), side_effect=change) as verify:
                    result, _ = fixture.call(require_permanent=True)
                self.assertEqual(result['data']['state'], 'needs_review')
                self.assertFalse(result['data'].get('url'))
                self.assertEqual(verify.call_count, 1)
                self.assertEqual(len(fixture.writes), 1)

    def test_folder_change_after_cached_proof_invalidates_response(self):
        for drive, fid in (('quark', 'root'), ('baidu', '42')):
            with self.subTest(drive=drive):
                fixture = self.fixture(drive)
                fixture.call(require_permanent=True)
                with patch.object(bridge, '_folder', side_effect=[fid, 'different-folder']) as lookup, \
                        patch.object(bridge, self.owned(drive), wraps=getattr(bridge, self.owned(drive))) as verify:
                    result, _ = fixture.call(require_permanent=True)
                self.assertEqual(result['data']['state'], 'needs_review')
                self.assertFalse(result['data'].get('url'))
                self.assertEqual(lookup.call_count, 2)
                self.assertEqual(verify.call_count, 1)
                self.assertEqual(len(fixture.writes), 1)

    def test_unknown_expiry_does_not_reuse_a_prior_requests_proof(self):
        for drive in ('quark', 'baidu'):
            with self.subTest(drive=drive):
                fixture = self.fixture(drive)
                self.assertEqual(fixture.call(require_permanent=True)[0]['data']['state'], 'available')
                if drive == 'quark':
                    fixture.expired_type = None
                else:
                    del fixture.records[0]['expiredType']
                result, _ = fixture.call(require_permanent=True)
                self.assertFalse(result['data'].get('url'))
                self.assertNotEqual(result['data']['state'], 'available')
                self.assertEqual(len(fixture.writes), 1)

    def test_notification_share_flow_keeps_its_live_listing(self):
        fixture = self.fixture('quark')
        with patch.object(bridge, '_owned_quark', wraps=bridge._owned_quark) as verify:
            result, _ = fixture.call()
        self.assertEqual(result['data']['state'], 'available')
        self.assertEqual(result['data']['files'][0]['path'], 'S01E03.mkv')
        self.assertEqual(verify.call_count, 1)
