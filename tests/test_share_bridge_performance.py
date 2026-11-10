"""A permanent-share request reuses its own current proof, never another request's."""
import unittest
from unittest.mock import patch

from integrations import cas_share_bridge as bridge
from tests import test_catalog_shares as fixtures


class ShareBridgePerformanceTests(unittest.TestCase):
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
