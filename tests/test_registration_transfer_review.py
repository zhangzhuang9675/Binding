"""Rehearse an interrupted transfer and admin recovery with an isolated destination."""
import tempfile
import unittest
from unittest.mock import Mock

from film_share.followup import task_key
from film_share.incremental_journal import incremental_run
from film_share.registration_run_guard import registration_run_scope
from film_share.registration_transfer_review import pending_transfers, review_transfer
from film_share.web_services import WebApp
from film_share.web_store import WebStore


class RegistrationTransferReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = WebApp(tmp.name)
        self.addCleanup(self.app.deliveries.close)
        with WebStore(self.app.web_path) as store:
            store.update({'cas_base_url': 'http://fixture.invalid', 'cas_token': 'fixture'})
        source = 'https://pan.baidu.com/s/fixture'
        self.task = {'taskname': '示例', 'account_name': 'B', 'shareurl': source, 'savepath': '/示例'}
        self.config = {'accounts': [{'name': 'B', 'drive_type': 'baidu', 'enabled': True}], 'tasklist': [self.task]}
        read = lambda: self.config
        self.app.transfer_links.task_reader = read
        resource = self.app.resources.save({'title': '示例', 'season': 1, 'description': '连载中',
                                            'source_links': [{'drive': 'baidu', 'url': source}]})
        self.app.transfer_links.confirm(resource['id'], resource['work_key'], self.task, task_key(self.task))
        self.service = self.app.service_id()
        self.scope = registration_run_scope(self.task, self.config, service=self.service,
                                            db_path=self.app.web_path, read_live=read)
        self.client = Mock(spec=['read_data', 'followup_snapshot'])
        self.client.read_data.side_effect = read
        self.own = {'complete': True, 'account_name': 'B', 'drive_type': 'baidu', 'folder_id': 'fixture-dir', 'files': []}
        self.client.followup_snapshot.return_value = self.own
        self.file = {'instalment': [1, '集', 26, []]}
        self.reserve(self.file)

    def reserve(self, item):
        with incremental_run(self.scope, db_path=self.app.web_path) as journal:
            journal.reconcile([])
            return journal.reserve([item])

    def pending(self):
        return pending_transfers(self.app, self.service, lambda: self.config)

    def review(self, row, absent=False):
        return review_transfer(self.app, {'task_key': row['task_key'], 'attempt_id': row['attempt_id'],
                                         'confirmed_absent': absent}, client_factory=lambda *_: self.client)['status']

    def test_uncertain_transfer_holds_both_sources_until_attested_and_rechecked(self):
        row, = self.pending()
        self.assertEqual((row['drive'], row['number'], row['season']), ('baidu', 26, 1))
        self.assertEqual(self.reserve(self.file), [])
        self.assertEqual(self.review(row), 'pending')
        self.assertEqual(self.reserve(self.file), [])
        self.assertEqual(self.review(row, True), 'released')
        self.assertEqual(self.reserve(self.file), [self.file])
        replacement, = self.pending()
        self.assertNotEqual(row['attempt_id'], replacement['attempt_id'])
        with self.assertRaises(ValueError):
            self.review(row, True)
        self.assertEqual(self.pending(), [replacement])

    def test_file_appearing_between_checks_confirms_and_blocks_duplicate(self):
        row, = self.pending()
        self.assertEqual(self.review(row), 'pending')
        self.own['files'] = [{'name': '示例第26集.mkv', 'path': '/示例/示例第26集.mkv', 'size': 2000}]
        self.assertEqual(self.review(row, True), 'confirmed')
        self.assertEqual(self.pending(), [])
        self.assertEqual(self.reserve(self.file), [])

    def test_partial_inventory_account_change_and_concurrent_worker_cannot_release(self):
        row, = self.pending()
        for field, value in [('complete', False), ('account_name', 'other'), ('drive_type', 'quark'), ('folder_id', '')]:
            with self.subTest(field=field):
                self.client.followup_snapshot.return_value = {**self.own, field: value}
                with self.assertRaises(ValueError):
                    self.review(row, True)
        self.client.followup_snapshot.return_value = self.own
        with incremental_run(self.scope, db_path=self.app.web_path), self.assertRaises(ValueError):
            self.review(row, True)
        self.task['savepath'] = '/其他目录'
        self.assertEqual(self.pending(), [])
        with self.assertRaises(ValueError):
            self.review(row, True)

    def test_existing_part_requires_review_instead_of_allowing_a_full_copy(self):
        issue = {'instalment': [1, '期', 8, []]}
        self.reserve(issue)
        row, = [r for r in self.pending() if r['number'] == 8]
        self.own['files'] = [{'name': '示例第8期下.mkv', 'path': '/示例/示例第8期下.mkv', 'size': 2000}]
        with self.assertRaises(ValueError):
            self.review(row, True)
        self.assertEqual(self.reserve(issue), [])
