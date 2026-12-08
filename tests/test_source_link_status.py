import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from film_share.cas_client import CasError
from film_share.followup import task_key
from film_share.remote_library import account_fingerprint, service_identity
from film_share.resources import Resources
from film_share.source_health import SourceHealthStore
from film_share.source_link_status import source_link_status, validate_manual_retry
from film_share.web_store import WebStore


class SourceLinkStatusTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / 'web.sqlite3'
        with WebStore(path) as store:
            store.update({'baidu_account': 'b', 'quark_account': 'q'})
        self.app = SimpleNamespace(web_path=path, resources=Resources(path),
                                   credentials=lambda: ('http://example.invalid', 'fixture-token'))
        self.baidu = 'https://pan.baidu.com/s/1demo?pwd=1234'
        self.quark = 'https://pan.quark.cn/s/demo'
        self.resource = self.app.resources.save({'title': '示例', 'description': '连载中', 'source_links': [
            {'drive': 'baidu', 'url': self.baidu}, {'drive': 'quark', 'url': self.quark},
            {'drive': 'baidu', 'url': self.baidu + '#/selected'}]})
        self.task = {'shareurl': self.baidu, 'account_name': 'b', 'taskname': '示例'}
        self.accounts = [{'drive_type': 'baidu', 'name': 'b', 'cookie': 'fixture-b'},
                         {'drive_type': 'quark', 'name': 'q', 'cookie': 'fixture-q'}]
        self.data = {'accounts': self.accounts, 'tasklist': [self.task]}
        factory = patch('film_share.source_link_status.CasClient')
        self.client = factory.start().return_value
        self.addCleanup(factory.stop)
        self.client.read_data.return_value = self.data
        self.client.source_link_status.return_value = {'state': 'available'}

    def resource_target(self, url):
        return {'resource_id': self.resource['id'], 'url': url}

    def read(self, *targets):
        return source_link_status(self.app, {'targets': list(targets)})['items']

    def test_task_and_registration_share_only_exact_account_source_and_access_parameters(self):
        task = {'task_key': task_key(self.task)}
        root = self.resource_target(self.baidu)
        nested = self.resource_target(self.baidu + '#/selected')
        quark = self.resource_target(self.quark)
        self.assertEqual([s['status'] for s in self.read(task, root, nested, quark)], ['unchecked'] * 4)
        self.client.source_link_status.assert_not_called()
        self.client.read_data.assert_called_once()
        verified = source_link_status(self.app, task, check=True)
        self.assertEqual(verified['status'], 'available')
        self.assertTrue(verified['checked_at'])
        self.client.source_link_status.assert_called_once_with('b', self.baidu)
        self.assertEqual(self.read(root, task), [verified, verified])
        self.assertEqual([s['status'] for s in self.read(nested, quark)], ['unchecked', 'unchecked'])
        self.accounts[0]['cookie'] = 'fixture-rotated'
        self.assertEqual(self.read(task)[0]['status'], 'unchecked')
        self.assertEqual(self.read(self.resource_target(self.baidu.replace('1234', '9999')))[0]['status'], 'changed')

    def test_failed_probe_and_wrong_password_are_distinct_from_expired(self):
        target = self.resource_target(self.quark)
        for state in ('empty', 'invalid', 'access_denied', 'auth_required', 'unavailable'):
            with self.subTest(state=state):
                self.client.source_link_status.return_value = {'state': state}
                self.assertEqual(source_link_status(self.app, target, check=True)['status'], state)
                self.assertEqual(self.read(target)[0]['status'], state)
        self.client.source_link_status.side_effect = CasError('fixture-network')
        self.assertEqual(source_link_status(self.app, target, check=True)['status'], 'unavailable')

    def test_followup_availability_does_not_prove_directory_has_content(self):
        SourceHealthStore(self.app.web_path).record(
            service=service_identity(*self.app.credentials()), followup_id=1, drive='quark', account='q',
            account_fingerprint=account_fingerprint(self.accounts[1]), source_url=self.quark, status='available')
        self.assertEqual(self.read(self.resource_target(self.quark))[0]['status'], 'unchecked')
        self.client.source_link_status.assert_not_called()

    def test_legacy_root_probe_cannot_verify_a_selected_folder(self):
        nested = self.baidu + '#/selected'
        SourceHealthStore(self.app.web_path).record(
            service=service_identity(*self.app.credentials()), followup_id=1, drive='baidu', account='b',
            account_fingerprint=account_fingerprint(self.accounts[0]), source_url=nested, status='available')
        self.assertEqual(self.read(self.resource_target(nested))[0]['status'], 'unchecked')

    def test_automatic_account_is_not_guessed_when_several_are_enabled(self):
        self.accounts.append({'drive_type': 'baidu', 'name': 'second', 'default': True})
        self.task['account_name'] = 'auto'
        target = {'task_key': task_key(self.task)}
        self.assertEqual(source_link_status(self.app, target, check=True)['status'], 'auth_required')
        self.client.source_link_status.assert_not_called()

    def test_changed_or_deleted_task_and_disabled_account_do_not_contact_a_provider(self):
        target = {'task_key': task_key(self.task)}
        self.task['shareurl'] = self.quark
        self.assertEqual(source_link_status(self.app, target, check=True)['status'], 'changed')
        self.accounts[0]['enabled'] = False
        self.assertEqual(source_link_status(self.app, self.resource_target(self.baidu), check=True)['status'], 'auth_required')
        self.app.resources.delete(self.resource['id'])
        self.assertEqual(self.read(self.resource_target(self.baidu))[0]['status'], 'changed')
        self.client.source_link_status.assert_not_called()

    def test_manual_retry_requires_current_readable_source_for_the_exact_task(self):
        self.task['shareurl_ban'] = 'old-empty'
        target = {'task_key': task_key(self.task)}
        retry = {'retry_paused': True, 'tasklist': [{'_binding_task_key': target['task_key'], 'shareurl_ban': 'old-empty'}]}
        for status in ('unchecked', 'empty', 'available', 'invalid'):
            with self.subTest(status=status):
                if status != 'unchecked':
                    self.client.source_link_status.return_value = {'state': status}
                    source_link_status(self.app, target, check=True)
                if status == 'available':
                    validate_manual_retry(self.app, retry)
                else:
                    with self.assertRaises(ValueError):
                        validate_manual_retry(self.app, retry)
        self.assertEqual(self.client.source_link_status.call_count, 3)

    def test_replacement_during_probe_does_not_receive_old_status(self):
        target = {'task_key': task_key(self.task)}
        def change(name, url):
            self.task['shareurl'] = self.quark
            return {'state': 'invalid'}
        self.client.source_link_status.side_effect = change
        self.assertEqual(source_link_status(self.app, target, check=True)['status'], 'changed')
        self.assertEqual(self.read(self.resource_target(self.baidu))[0]['status'], 'unchecked')
