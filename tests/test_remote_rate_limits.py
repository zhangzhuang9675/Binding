import tempfile
import unittest

from film_share.cas_client import CasError
from film_share.remote_library import RemoteLibrary


class FakeClient:
    def __init__(self, fail=None):
        self.fail = fail
        self.calls = 0

    def read_data(self):
        return {'accounts': [{'name': 'q', 'drive_type': 'quark', 'enabled': True}],
                'tasklist': [{'taskname': '作品', 'account_name': 'q', 'savepath': '/影视'}]}

    def read_directory(self, account, drive, fid):
        self.calls += 1
        if self.fail:
            raise CasError(self.fail)
        return {'folders': [], 'complete': True}


class RemoteRateLimitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.credentials = lambda: ('https://cas.invalid', 'fixture-token')
        self.library = RemoteLibrary(self.temp.name + '/web.sqlite3', self.credentials)
        self.addCleanup(self.library.stop)
        self.service = self.library.current()
        self.client = FakeClient()
        self.library.discover(self.service, self.client.read_data())

    def test_background_gate_allows_one_request_then_waits_for_interval(self):
        self.assertTrue(self.library.process_next(self.service, self.client, respect_rate_limit=True))
        self.assertFalse(self.library.process_next(self.service, self.client, respect_rate_limit=True))
        self.assertEqual(self.client.calls, 1)
        account = self.library.state(self.service)['accounts'][0]
        self.assertEqual(account['health'], 'healthy')
        self.assertTrue(account['last_success_at'])

    def test_auth_error_stops_only_the_account_without_automatic_retry(self):
        failing = FakeClient('401 unauthorized')
        self.assertTrue(self.library.process_next(self.service, failing, respect_rate_limit=True))
        state = self.library.state(self.service)['accounts'][0]
        self.assertEqual(state['health'], 'auth_required')
        self.assertEqual(state['last_error_code'], 'auth_required')
        self.assertFalse(self.library.process_next(self.service, failing, respect_rate_limit=True))
        self.assertEqual(failing.calls, 1)


if __name__ == '__main__':
    unittest.main()
