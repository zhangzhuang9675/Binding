import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from film_share.incremental_journal import IncrementalRunUnavailable, incremental_run
from film_share.web_store import WebStore


class IncrementalJournalTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'web.sqlite3'
        with WebStore(self.path):
            pass
        self.scope = {'service': 'engine', 'drive': 'baidu', 'account': 'A', 'path': '/节目',
                      'account_fingerprint': 'identity', 'resource': {'work_key': 'work'}}

    def run_at(self, scope=None):
        return incremental_run(scope or self.scope, db_path=self.path)

    @staticmethod
    def part(n, *parts, season=1):
        return {'instalment': [season, '期', n, list(parts)]}

    def test_concurrent_same_destination_runs_require_a_fresh_scan_and_other_drives_can_work(self):
        with self.run_at():
            with self.assertRaises(IncrementalRunUnavailable), self.run_at():
                self.fail('overlapping scan')
            with self.run_at({**self.scope, 'drive': 'quark'}):
                pass
        with self.run_at() as journal:
            with self.assertRaises(IncrementalRunUnavailable):
                journal.reserve([self.part(6)])

    def test_unconfirmed_save_survives_restart_and_does_not_block_other_numbers_or_missing_parts(self):
        upper, lower, both, following = self.part(8, '上'), self.part(8, '下'), self.part(8, '上', '下'), self.part(9)
        with self.run_at() as journal:
            journal.reconcile([])
            self.assertEqual(journal.reserve([upper, upper]), [upper])
        with self.run_at() as journal:
            journal.reconcile([])
            self.assertEqual(journal.reserve([both, self.part(8), self.part(8, '上', season=None), lower, following]),
                             [lower, following])
        with self.run_at() as journal:
            journal.reconcile([upper['instalment'], lower['instalment']])
            self.assertEqual(journal.reserve([following]), [])
        # Removing or moving a previously confirmed copy must not resubmit the same issue.
        with self.run_at() as journal:
            journal.reconcile([])
            self.assertEqual(journal.reserve([both, following]), [])

    def test_definitively_rejected_file_can_retry_without_releasing_other_unknown_saves(self):
        with self.run_at() as journal:
            journal.reconcile([])
            first, other = self.part(2), self.part(3)
            journal.reserve([first, other])
            journal.reject([first])
            self.assertEqual(journal.reserve([first, other]), [first])

    def test_unmarked_issue_cannot_confirm_a_pending_part_until_full_edition_is_proven(self):
        lower, whole = self.part(8, '下'), self.part(8)
        with self.run_at() as journal:
            journal.reconcile([])
            journal.reserve([lower])
            journal.reconcile([whole['instalment']])
            self.assertEqual(journal.db.execute('SELECT confirmed FROM registration_file_transfers').fetchone()[0], 0)
            journal.reconcile([whole['instalment']], full_editions=[whole['instalment']])
            self.assertEqual(journal.db.execute('SELECT confirmed FROM registration_file_transfers').fetchone()[0], 1)

    def test_legacy_submission_before_service_upgrade_is_recoverable_after_migration(self):
        path = self.path.parent / 'old.sqlite3'
        item = self.part(8, '下')
        with patch('film_share.web_store.WEB_SCHEMA_VERSION', 18), WebStore(path):
            with incremental_run(self.scope, db_path=path) as journal:
                journal.reconcile([])
                self.assertEqual(journal.reserve([item]), [item])
        with WebStore(path) as store:
            row = store.db.execute('SELECT parts,confirmed,attempt_id FROM registration_file_transfers').fetchone()
            self.assertEqual((row[0], row[1]), (4, 0))
            self.assertRegex(row[2], r'^[a-f0-9]{32}$')
        with incremental_run(self.scope, db_path=path) as journal:
            journal.reconcile([])
            self.assertEqual(journal.reserve([item]), [])

    def test_upgrade_between_worker_scan_and_submission_assigns_a_recovery_id(self):
        path = self.path.parent / 'in-flight.sqlite3'
        with patch('film_share.web_store.WEB_SCHEMA_VERSION', 18), WebStore(path):
            pass
        with incremental_run(self.scope, db_path=path) as journal:
            journal.reconcile([])
            with WebStore(path):
                pass
            journal.reserve([self.part(8, '下')])
            attempt, = journal.db.execute('SELECT attempt_id FROM registration_file_transfers').fetchone()
            self.assertRegex(attempt, r'^[a-f0-9]{32}$')
