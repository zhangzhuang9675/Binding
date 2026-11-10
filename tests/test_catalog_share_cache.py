"""Short-lived previews never replace fresh copy/notification verification."""
import copy
import json
import sqlite3
import tempfile
import threading
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from unittest.mock import patch

from film_share.cas_client import CasError
from film_share.models import Drive, Folder
from film_share.web_services import WebApp


class CatalogShareCacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = WebApp(self.temp.name)
        self.app.save_settings({'cas_base_url': 'http://fixture', 'cas_token': 'fixture'})
        self.account = {'drive': 'baidu', 'account': 'b', 'enabled': True, 'linked': True}
        self.folder = Folder(Drive.BAIDU, 'b', 'b1', 'shows', '/shows')
        self.raw_account = {'name': 'b', 'drive_type': 'baidu', 'cookie': 'private-fixture-cookie'}
        self.payload = {'drive': 'baidu', 'account': 'b', 'folder_id': 'b1', 'path': '/shows'}
        self.result = {'state': 'verified', 'permanent': True, 'url': 'https://pan.baidu.com/s/fixture?pwd=1234',
                       'verified_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
                       'reason': 'Verified fixture'}
        self.patchers = [
            patch.object(self.app.remote, 'state', side_effect=lambda _s: {'accounts': [copy.deepcopy(self.account)]}),
            patch.object(self.app.remote, 'folders', side_effect=lambda _s: [self.folder]),
            patch('film_share.web_services.CasClient', return_value=types.SimpleNamespace(read_data=self.config)),
            patch.object(self.app.own_shares, 'permanent', side_effect=lambda *_a, **_k: copy.deepcopy(self.result)),
        ]
        self.mocks = [item.start() for item in self.patchers]
        self.verify = self.mocks[-1]
        self.config_reads = 0

    def config(self):
        self.config_reads += 1
        return {'accounts': [copy.deepcopy(self.raw_account)], 'tasklist': []}

    def tearDown(self):
        for item in reversed(self.patchers):
            item.stop()
        self.app.deliveries.close()
        self.temp.cleanup()

    def auto(self):
        return self.app.catalog_share({**self.payload, 'refresh': False})

    def test_second_auto_preview_uses_proof_but_rechecks_current_account_once(self):
        first = self.auto()
        second = self.auto()
        self.assertEqual(first['url'], self.result['url'])
        self.assertEqual(second['url'], first['url'])
        self.assertIs(second['cached'], True)
        self.verify.assert_called_once()
        self.assertEqual(self.config_reads, 2)
        self.assertNotIn('cookie', json.dumps(second))

    def test_default_and_explicit_copy_always_verify_and_refresh_cache(self):
        self.auto()
        self.app.catalog_share(self.payload)
        self.app.catalog_share({**self.payload, 'refresh': True})
        self.assertEqual(self.verify.call_count, 3)
        self.assertIs(self.auto()['cached'], True)
        self.assertEqual(self.verify.call_count, 3)

    def test_cache_expires_after_five_minutes_and_survives_reopen(self):
        from film_share.catalog_share_cache import CatalogShareCache
        now = [1000000.0]
        self.app.catalog_shares.clock = lambda: now[0]
        self.auto()
        self.app.catalog_shares = CatalogShareCache(self.app.web_path, clock=lambda: now[0])
        now[0] += 299
        self.assertIs(self.auto()['cached'], True)
        now[0] += 1
        self.auto()
        self.assertEqual(self.verify.call_count, 2)

    def test_cookie_service_and_exact_folder_changes_cannot_reuse_cached_proof(self):
        self.auto()
        self.raw_account['cookie'] = 'different-account-session'
        self.auto()
        self.assertEqual(self.verify.call_count, 2)
        self.app.save_settings({'cas_base_url': 'http://other', 'cas_token': 'other'})
        self.auto()
        self.assertEqual(self.verify.call_count, 3)
        self.folder = Folder(Drive.BAIDU, 'b', 'new', 'shows', '/shows')
        with self.assertRaises(ValueError):
            self.auto()
        self.payload['folder_id'] = 'new'
        self.auto()
        self.assertEqual(self.verify.call_count, 4)
        self.folder = Folder(Drive.BAIDU, 'b', 'new', 'moved', '/moved')
        self.payload['path'] = '/moved'
        self.auto()
        self.assertEqual(self.verify.call_count, 5)

    def test_unlinked_disabled_or_removed_account_blocks_cached_preview(self):
        self.auto()
        self.account['linked'] = False
        with self.assertRaises(ValueError):
            self.auto()
        self.account['linked'] = True
        self.raw_account['enabled'] = False
        with self.assertRaises(CasError):
            self.auto()
        self.assertEqual(self.verify.call_count, 1)

    def test_failure_on_force_read_invalidates_previous_preview(self):
        self.auto()
        self.result = {'state': 'unavailable', 'reason': 'fixture failure'}
        with self.assertRaisesRegex(ValueError, 'fixture failure'):
            self.app.catalog_share(self.payload)
        self.result = {'state': 'verified', 'permanent': True, 'url': 'https://pan.baidu.com/s/other',
                       'verified_at': datetime.now(timezone.utc).isoformat(timespec='seconds')}
        self.assertEqual(self.auto()['url'], self.result['url'])
        self.assertEqual(self.verify.call_count, 3)

    def test_exception_on_force_read_and_negative_auto_results_are_not_cached(self):
        self.auto()
        self.verify.side_effect = CasError('fixture connection failure')
        with self.assertRaises(CasError):
            self.app.catalog_share(self.payload)
        with self.assertRaises(CasError):
            self.auto()
        self.assertEqual(self.verify.call_count, 3)
        self.verify.side_effect = None
        self.verify.return_value = {'state': 'unknown', 'reason': 'not confirmed'}
        for _ in range(2):
            with self.assertRaises(ValueError):
                self.auto()
        self.assertEqual(self.verify.call_count, 5)

    def test_bad_refresh_or_unknown_fields_never_reach_remote_verification(self):
        for change in ({'refresh': 0}, {'refresh': 1}, {'refresh': None}, {'refresh': 'false'}, {'other': True}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.app.catalog_share({**self.payload, **change})
        for payload in (None, [], 'bad'):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                self.app.catalog_share(payload)
        self.verify.assert_not_called()
        self.assertEqual(self.config_reads, 0)

    def test_changed_connection_or_unlink_during_verification_cannot_cache_a_result(self):
        def mutate(*_a, **_k):
            self.account['linked'] = False
            return self.result
        self.verify.side_effect = mutate
        with self.assertRaises(ValueError):
            self.auto()
        self.account['linked'] = True
        self.verify.side_effect = lambda *_a, **_k: self.result
        self.auto()
        self.assertEqual(self.verify.call_count, 2)

    def test_overlapping_auto_reads_share_one_verified_result(self):
        started, release = threading.Event(), threading.Event()
        def verify(*_a, **_k):
            started.set()
            self.assertTrue(release.wait(5))
            return self.result
        self.verify.side_effect = verify
        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(self.auto)
            self.assertTrue(started.wait(5))
            second = pool.submit(self.auto)
            release.set()
            values = [first.result(5), second.result(5)]
        self.assertEqual(self.verify.call_count, 1)
        self.assertEqual([row['url'] for row in values], [self.result['url']]*2)

    def test_unidentified_legacy_client_does_not_use_cache(self):
        with patch.object(self.app.remote, 'validate_account', return_value=None):
            self.auto()
            self.auto()
        self.assertEqual(self.verify.call_count, 2)


class CatalogShareCacheStorageTests(unittest.TestCase):
    def test_malformed_future_expired_and_cross_provider_rows_are_not_returned(self):
        from film_share.catalog_share_cache import CatalogShareCache
        with tempfile.TemporaryDirectory() as temporary:
            cache = CatalogShareCache(temporary+'/cache.sqlite3', clock=lambda: 1000.0)
            key = cache.key('service', 'baidu', 'b', 'a'*64, 'folder', '/shows')
            good = {'state': 'verified', 'permanent': True, 'url': 'https://pan.baidu.com/s/good',
                    'verified_at': datetime.now(timezone.utc).isoformat(timespec='seconds')}
            cache.put(key, 'baidu', good)
            self.assertEqual(cache.get(key, 'baidu')['url'], good['url'])
            for payload, checked in (([], 1000), ('broken',1000), ({**good,'permanent':False},1000),
                                     ({**good,'url':'https://pan.quark.cn/s/other'},1000),
                                     (good,1001), (good,700)):
                with closing(sqlite3.connect(cache.path)) as db, db:
                    db.execute('INSERT OR REPLACE INTO catalog_share_cache(key,checked_at,payload) VALUES (?,?,?)',
                               (key, checked, json.dumps(payload)))
                self.assertIsNone(cache.get(key, 'baidu'), (payload,checked))

    def test_account_fingerprint_tracks_config_without_exposing_raw_values(self):
        from film_share.remote_library import RemoteLibrary
        with tempfile.TemporaryDirectory() as temporary:
            remote = RemoteLibrary(temporary+'/web.sqlite3', lambda: ('',''))
            account = {'name':'b','drive_type':'baidu','cookie':'private-one'}
            client = types.SimpleNamespace(read_data=lambda: {'accounts':[account], 'tasklist':[]})
            first = remote.validate_account(client, 'baidu', 'b')
            self.assertRegex(first, r'^[a-f0-9]{64}$')
            self.assertEqual(remote.validate_account(client, 'baidu', 'b'), first)
            account['cookie'] = 'private-two'
            self.assertNotEqual(remote.validate_account(client, 'baidu', 'b'), first)
            client.read_data = lambda: {'accounts':[account,account], 'tasklist':[]}
            with self.assertRaises(CasError):
                remote.validate_account(client, 'baidu', 'b')
