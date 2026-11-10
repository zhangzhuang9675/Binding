"""Directory share statistics preserve provider scope and never create shares."""
import copy
import http.client
import json
import tempfile
import threading
import unittest
from unittest.mock import patch

from film_share.cas_client import CasClient, CasError
from film_share.models import Drive, Folder
from film_share.web_services import WebApp


class CatalogStatisticsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = WebApp(self.temp.name)
        self.app.save_settings({'cas_base_url': 'http://fixture', 'cas_token': 'fixture'})
        self.account = {'drive': 'baidu', 'account': 'b', 'enabled': True, 'linked': True}
        self.folder = Folder(Drive.BAIDU, 'b', '/shows', 'shows', '/shows')
        self.body = {'drive': 'baidu', 'account': 'b'}
        self.response = {'account_name': 'b', 'drive_type': 'baidu', 'state': 'available',
                         'complete': True, 'updated_at': '2026-11-10T03:00:00+00:00',
                         'record_count': 2, 'reason_code': '', 'folder_stats': {
                             '/shows': {'views': 15, 'downloads': 0, 'saves': 3,
                                        'share_count': 2, 'state': 'available'}}}

    def tearDown(self):
        self.app.deliveries.close()
        self.temp.cleanup()

    def call(self):
        with patch.object(self.app.remote, 'state', return_value={'accounts': [self.account]}), \
                patch.object(self.app.remote, 'folders', return_value=[self.folder]), \
                patch.object(self.app.remote, 'validate_account'), \
                patch.object(CasClient, 'read_share_statistics', return_value=copy.deepcopy(self.response), create=True) as fetch:
            result = self.app.catalog_statistics(self.body)
            return result, fetch.call_args

    def test_stats_use_exact_linked_account_and_only_current_index_without_sharing(self):
        with patch.object(self.app.own_shares, 'permanent') as create:
            result, call = self.call()
        self.assertEqual(result['folder_stats']['/shows']['views'], 15)
        self.assertEqual(result['folder_stats']['/shows']['downloads'], 0)
        self.assertEqual(result['scope'], 'all_recognized_shares')
        self.assertEqual(call.args, ('b', [{'folder_id': '/shows', 'path': '/shows'}]))
        create.assert_not_called()

    def test_unlinked_account_and_unexpected_payload_are_rejected_before_read(self):
        for body, account in ((self.body, {**self.account, 'linked': False}),
                              ({**self.body, 'share_url': 'private'}, self.account)):
            self.body, self.account = body, account
            with self.subTest(body=body), self.assertRaises(ValueError):
                self.call()

    def test_untrusted_stats_are_allowlisted_and_not_exposed_as_known_zero(self):
        self.response['private_cookie'] = 'private-value'
        self.response['folder_stats']['/other'] = {'private': 'private-value'}
        self.response['folder_stats']['/shows']['url'] = 'private-value'
        self.response['folder_stats']['/shows']['downloads'] = None
        result, _ = self.call()
        self.assertIsNone(result['folder_stats']['/shows']['downloads'])
        self.assertNotIn('/other', result['folder_stats'])
        self.assertNotIn('private-value', str(result))

    def test_wrong_account_or_invalid_counter_cannot_display_statistics(self):
        original = copy.deepcopy(self.response)
        for change in ({'account_name': 'other'}, {'drive_type': 'quark'},
                       {'folder_stats': {'/shows': {'views': True, 'downloads': 0, 'saves': 0,
                                                    'share_count': 1, 'state': 'available'}}}):
            self.response = {**original, **change}
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.call()

    def test_connection_change_during_read_discards_the_result(self):
        with patch.object(self.app, 'service_id', return_value='changed'), self.assertRaises(ValueError):
            self.call()

    def test_partial_or_unavailable_stats_keep_safe_reason_and_nulls(self):
        self.response.update(state='partial', complete=False, reason_code='history_incomplete')
        result, _ = self.call()
        self.assertFalse(result['complete'])
        self.assertIn('未完整', result['reason'])
        self.response.update(state='unsupported', reason_code='unsupported')
        self.response['folder_stats'] = {}
        result, _ = self.call()
        self.assertEqual(result['state'], 'unsupported')
        self.assertFalse(result['folder_stats'])


class StatisticsClientTests(unittest.TestCase):
    def test_statistics_transport_is_separate_from_owned_share_creation(self):
        calls = []
        def transport(method, path, body):
            calls.append((method, path, body))
            data = {'share_statistics': True} if method == 'GET' else {'state': 'available'}
            return 200, json.dumps({'success': True, 'data': data}).encode()
        value = CasClient('http://fixture', 'fixture', transport).read_share_statistics(
            'b', [{'folder_id': '/shows', 'path': '/shows'}])
        self.assertEqual(value['state'], 'available')
        self.assertEqual(calls[-1], ('POST', '/api/binding/share-statistics', {
            'account_name': 'b', 'folders': [{'folder_id': '/shows', 'path': '/shows'}]}))
        self.assertFalse(any('owned-share' in path for _, path, _ in calls))

    def test_missing_capability_is_explicitly_unsupported(self):
        def transport(method, path, body):
            return 200, b'{"success":true,"data":{}}'
        with self.assertRaises(CasError):
            CasClient('http://fixture', 'fixture', transport).read_share_statistics('b', [])


class StatisticsHttpTests(unittest.TestCase):
    def test_statistics_route_requires_login_and_csrf_and_returns_safe_result(self):
        from film_share.web_server import create_server
        with tempfile.TemporaryDirectory() as temporary:
            server = create_server('127.0.0.1', 0, temporary)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            origin = f'http://127.0.0.1:{server.server_port}'
            def request(path, body, cookie='', csrf=''):
                connection = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=5)
                connection.request('POST', path, json.dumps(body), headers={
                    'Content-Type': 'application/json', 'Origin': origin,
                    'Cookie': cookie, 'X-CSRF-Token': csrf})
                response = connection.getresponse()
                status, session_cookie = response.status, response.getheader('Set-Cookie', '').split(';')[0]
                value = json.loads(response.read())
                connection.close()
                return status, value, session_cookie
            try:
                payload = {'drive': 'baidu', 'account': 'fixture'}
                self.assertEqual(request('/api/inventory/statistics', payload)[0], 401)
                status, session, cookie = request('/api/setup', {'password': 'fixture-password'})
                self.assertEqual(status, 200)
                self.assertEqual(request('/api/inventory/statistics', payload, cookie, 'wrong')[0], 403)
                expected = {'drive': 'baidu', 'account': 'fixture', 'folder_stats': {}, 'state': 'available'}
                with patch.object(server.app, 'catalog_statistics', return_value=expected) as read:
                    status, result, _ = request('/api/inventory/statistics', payload, cookie, session['csrf'])
                    self.assertEqual(status, 200)
                    self.assertEqual(result, expected)
                    read.assert_called_once_with(payload)
            finally:
                server.shutdown()
                server.server_close()
                thread.join()
