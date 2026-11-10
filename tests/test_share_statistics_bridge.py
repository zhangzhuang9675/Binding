"""Authenticated share counters never visit public links or create shares."""
import copy
import json
import types
import unittest
from unittest.mock import patch


class ShareStatisticsBridgeTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.records = [
            {'shareId': 1, 'fsIds': [42], 'vCnt': 10, 'dCnt': 2, 'tCnt': 3},
            {'shareId': 2, 'fsIds': [42], 'vCnt': 4, 'dCnt': 0, 'tCnt': 1},
            {'shareId': 3, 'fsIds': [77], 'vCnt': 9, 'dCnt': 8, 'tCnt': 7},
        ]
        self.metadata = [
            {'path': '/shows', 'fs_id': 42, 'isdir': 1},
            {'path': '/empty', 'fs_id': 99, 'isdir': 1},
        ]
        self.adapter = types.SimpleNamespace(cookie='private-cookie', _request=self.request)
        self.env = {'config_data': {'accounts': [{'name': 'b', 'drive_type': 'baidu'}]},
                    'get_account_by_name': lambda name: (self.adapter, 'baidu')}
        self.payload = {'account_name': 'b', 'folders': [
            {'folder_id': '/shows', 'path': '/shows'}, {'folder_id': '/empty', 'path': '/empty'}]}

    def request(self, method, url, params=None, **kwargs):
        self.calls.append((method, url, copy.deepcopy(params)))
        self.assertEqual(method, 'GET')
        if url.endswith('/api/filemetas'):
            targets = json.loads(params['target'])
            rows = [row for row in self.metadata if row['path'] in targets]
            return types.SimpleNamespace(json=lambda: {'errno': 0, 'info': copy.deepcopy(rows)})
        if url.endswith('/share/record'):
            rows = self.records if params['page'] == '1' else []
            return types.SimpleNamespace(json=lambda: {'errno': 0, 'list': copy.deepcopy(rows), 'count': len(rows)})
        raise AssertionError('Unexpected request (public link or mutation)')

    def call(self, **values):
        from integrations.cas_share_stats_bridge import statistics_response
        payload = {**self.payload, **values}
        return statistics_response(self.env, payload)

    def test_aggregates_all_exact_single_root_shares_and_distinguishes_no_share(self):
        body, status = self.call()
        self.assertEqual(status, 200)
        data = body['data']
        self.assertTrue(data['complete'])
        self.assertEqual(data['state'], 'available')
        self.assertEqual(data['folder_stats']['/shows'],
                         {'views': 14, 'downloads': 2, 'saves': 4, 'share_count': 2, 'state': 'available'})
        self.assertEqual(data['folder_stats']['/empty'],
                         {'views': None, 'downloads': None, 'saves': None, 'share_count': 0, 'state': 'no_shares'})
        self.assertEqual(sum(url.endswith('/api/filemetas') for _, url, _ in self.calls), 1)
        self.assertEqual(sum(url.endswith('/share/record') for _, url, _ in self.calls), 2)
        self.assertNotIn('private-cookie', str(body))

    def test_counts_follow_current_numeric_id_even_if_historical_path_is_stale(self):
        self.records[0]['typicalPath'] = '/old-name'
        self.records[1]['typicalPath'] = '/other-name'
        body, _ = self.call()
        self.assertEqual(body['data']['folder_stats']['/shows']['views'], 14)

    def test_multiroot_share_is_excluded_instead_of_counted_for_each_folder(self):
        self.records.append({'shareId': 4, 'fsIds': [42, 99], 'vCnt': 100, 'dCnt': 100, 'tCnt': 100})
        body, _ = self.call()
        data = body['data']
        self.assertEqual(data['state'], 'partial')
        self.assertEqual(data['folder_stats']['/shows']['views'], 14)
        self.assertIsNone(data['folder_stats']['/empty']['views'])
        self.assertNotEqual(data['folder_stats']['/empty']['state'], 'no_shares')

    def test_missing_counter_keeps_that_metric_unknown_without_turning_it_into_zero(self):
        del self.records[1]['dCnt']
        body, _ = self.call()
        data = body['data']
        self.assertEqual(data['state'], 'partial')
        self.assertEqual(data['folder_stats']['/shows']['views'], 14)
        self.assertIsNone(data['folder_stats']['/shows']['downloads'])
        self.assertEqual(data['folder_stats']['/shows']['saves'], 4)

    def test_duplicate_share_ids_never_double_count_and_mark_incomplete(self):
        self.records.append(copy.deepcopy(self.records[0]))
        body, _ = self.call()
        data = body['data']
        self.assertFalse(data['complete'])
        self.assertEqual(data['state'], 'partial')
        self.assertEqual(data['folder_stats']['/shows']['views'], 14)
        self.assertEqual(data['folder_stats']['/empty']['state'], 'unavailable')

    def test_history_failure_returns_no_fake_zeros_or_private_errors(self):
        original = self.request
        def request(method, url, **kwargs):
            if url.endswith('/share/record'):
                raise TimeoutError('private-cookie-and-url')
            return original(method, url, **kwargs)
        self.adapter._request = request
        body, _ = self.call()
        self.assertEqual(body['data']['state'], 'unavailable')
        self.assertFalse(body['data']['complete'])
        self.assertIsNone(body['data']['folder_stats']['/shows']['views'])
        self.assertNotIn('private-', str(body))

    def test_directory_identity_mismatch_is_not_assigned_other_folder_counters(self):
        payload = copy.deepcopy(self.payload)
        payload['folders'][0]['folder_id'] = '123'
        body, _ = self.call(folders=payload['folders'])
        self.assertEqual(body['data']['folder_stats']['123']['state'], 'unavailable')
        self.assertIsNone(body['data']['folder_stats']['123']['views'])

    def test_disabled_unknown_or_ambiguous_account_does_not_query_provider(self):
        for accounts in ([], [{'name': 'b', 'drive_type': 'baidu', 'enabled': False}],
                         [{'name': 'b', 'drive_type': 'baidu'}] * 2):
            self.env['config_data']['accounts'] = accounts
            body, status = self.call()
            self.assertNotEqual(status, 200)
        self.assertEqual(self.calls, [])

    def test_malformed_folder_inputs_are_rejected_without_requests(self):
        cases = ([{'folder_id': '/shows', 'path': '/shows/../other'}],
                 [{'folder_id': '/shows', 'path': '/shows'}] * 2,
                 [{'folder_id': 42, 'path': '/shows'}])
        for folders in cases:
            body, status = self.call(folders=folders)
            self.assertEqual(status, 400)
        self.assertEqual(self.calls, [])

    def test_quark_is_explicitly_unsupported_without_proven_share_root_ids(self):
        self.env['config_data']['accounts'][0]['drive_type'] = 'quark'
        self.env['get_account_by_name'] = lambda name: (self.adapter, 'quark')
        body, status = self.call()
        self.assertEqual(status, 200)
        self.assertEqual(body['data']['state'], 'unsupported')
        self.assertIsNone(body['data']['folder_stats']['/shows']['views'])
        self.assertEqual(self.calls, [])

    def test_account_change_during_read_discards_old_counts(self):
        original = self.request
        def request(*args, **kwargs):
            response = original(*args, **kwargs)
            self.adapter.cookie = 'changed-cookie'
            return response
        self.adapter._request = request
        body, _ = self.call()
        self.assertEqual(body['data']['state'], 'unavailable')
        self.assertIsNone(body['data']['folder_stats']['/shows']['views'])

    def test_another_accounts_read_does_not_block_this_accounts_statistics(self):
        import threading
        lock = threading.Lock()
        lock.acquire()
        self.env['_binding_share_statistics_lock'] = lock
        self.env['_binding_share_statistics_locks'] = {('baidu', 'other'): lock}
        body, status = self.call()
        self.assertEqual(status, 200)
        self.assertEqual(body['data']['state'], 'available')
        self.assertTrue(self.calls)

    def test_same_account_concurrent_read_stops_without_provider_requests(self):
        import threading
        lock = threading.Lock()
        lock.acquire()
        self.env['_binding_share_statistics_locks'] = {('baidu', 'b'): lock}
        body, status = self.call()
        self.assertEqual(status, 200)
        self.assertEqual(body['data']['state'], 'unavailable')
        self.assertEqual(body['data']['reason_code'], 'statistics_busy')
        self.assertEqual(self.calls, [])

    def test_read_budget_expiration_does_not_continue_remote_requests(self):
        from integrations import cas_share_stats_bridge as bridge
        with patch.object(bridge.time, 'monotonic', side_effect=[0, 26, 26, 26, 26, 26]):
            body, status = self.call()
        self.assertEqual(status, 200)
        self.assertFalse(body['data']['complete'])
        self.assertEqual(self.calls, [])


if __name__ == '__main__':
    unittest.main()
