import json
import re
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from film_share.cas_client import CasClient
from film_share.models import Drive, DriveResult, Folder, TransferRequest, Work
from film_share.store import Store
from film_share.workflow import can_deliver_group_message, submit_transfer, task_payload


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(str(Path(self.temp.name) / "state.sqlite3"))
        self.store.upsert_work(Work("one", "示例剧", 2026, 1))
        self.request = TransferRequest("one", Drive.QUARK, "q-main", "https://pan.quark.cn/s/example", "/影视/原名")

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def client(self, calls, *, timeout=False, existing=False, account_drive="quark"):
        def transport(method, path, body):
            calls.append((method, path, body))
            if path == "/data":
                data = {"accounts": [{"name": "q-main", "drive_type": account_drive, "enabled": True}], "tasklist": []}
                if existing:
                    data["tasklist"] = [{"taskname": "old-name", "shareurl": self.request.source_url, "savepath": self.request.save_path, "account_name": "q-main"}]
                return 200, json.dumps({"success": True, "data": data}).encode()
            if timeout:
                raise TimeoutError
            return 200, b'{"success":true,"code":0,"message":"ok","data":{}}'
        return CasClient("http://localhost:5005", "test-only", transport)

    def test_one_available_drive_satisfies_gate(self):
        self.assertTrue(can_deliver_group_message((DriveResult(Drive.BAIDU, "available", "f1", "https://pan.baidu.com/s/example"), DriveResult(Drive.QUARK, "failed"))))
        for result in (
            DriveResult(Drive.BAIDU, "saved", "f1"),
            DriveResult(Drive.BAIDU, "available", "f1", "https://pan.quark.cn/s/wrong"),
            DriveResult(Drive.BAIDU, "available", None, "https://pan.baidu.com/s/example"),
        ):
            self.assertFalse(can_deliver_group_message((result,)))
        self.assertFalse(can_deliver_group_message(()))

    def test_dry_run_never_contacts_remote_or_reserves(self):
        self.assertEqual(submit_transfer(self.store, None, self.request), "dry_run")
        self.assertIsNone(self.store.transfer_status(self.request))

    def test_duplicate_submission_stays_submitted_not_saved(self):
        calls = []
        client = self.client(calls)
        self.assertEqual(submit_transfer(self.store, client, self.request, dry_run=False), "submitted")
        self.assertEqual(submit_transfer(self.store, client, self.request, dry_run=False), "submitted")
        self.assertEqual(sum(method == "POST" for method, _, _ in calls), 1)
        payload = next(body for method, _, body in calls if method == "POST")
        self.assertEqual(payload["replace"], "")
        self.assertEqual(payload["account_name"], "q-main")
        self.assertEqual(payload["savepath"], "/影视/原名")

    def test_unknown_result_is_not_resubmitted(self):
        calls = []
        client = self.client(calls, timeout=True)
        self.assertEqual(submit_transfer(self.store, client, self.request, dry_run=False), "unknown")
        self.assertEqual(submit_transfer(self.store, client, self.request, dry_run=False), "unknown")
        self.assertEqual(sum(method == "POST" for method, _, _ in calls), 1)

    def test_unknown_remote_result_with_local_projection_failure_is_still_unknown(self):
        calls = []
        client = self.client(calls, timeout=True)
        with patch.object(self.store, 'set_transfer_status', side_effect=sqlite3.OperationalError('fixture')):
            self.assertEqual(submit_transfer(self.store, client, self.request, dry_run=False), 'unknown')
        self.assertEqual(sum(method == "POST" for method, _, _ in calls), 1)

    def test_existing_remote_task_is_reused(self):
        calls = []
        self.assertEqual(submit_transfer(self.store, self.client(calls, existing=True), self.request, dry_run=False), "submitted")
        self.assertFalse(any(method == "POST" for method, _, _ in calls))

    def test_existing_remote_task_with_local_projection_failure_is_unknown(self):
        calls = []
        client = self.client(calls, existing=True)
        with patch.object(self.store, 'set_transfer_status', side_effect=sqlite3.OperationalError('fixture')):
            self.assertEqual(submit_transfer(self.store, client, self.request, dry_run=False), 'unknown')
        self.assertFalse(any(method == "POST" for method, _, _ in calls))

    def test_existing_confirmed_folder_is_not_transferred(self):
        folder = Folder(Drive.QUARK, "q-main", "f1", "原名", "/影视/原名")
        self.store.upsert_folder(folder)
        self.store.confirm_link("one", folder.drive, folder.account, folder.folder_id)
        self.assertEqual(submit_transfer(self.store, None, self.request, dry_run=False), "existing")
        self.assertIsNone(self.store.transfer_status(self.request))

    def test_wrong_account_type_is_rejected_before_submission(self):
        calls = []
        with self.assertRaises(ValueError):
            submit_transfer(self.store, self.client(calls, account_drive="baidu"), self.request, dry_run=False)
        self.assertFalse(any(method == "POST" for method, _, _ in calls))
        self.assertIsNone(self.store.transfer_status(self.request))

    def test_source_domain_must_match_drive(self):
        bad = TransferRequest("one", Drive.QUARK, "q-main", "https://pan.quark.cn.evil.test/s/example", "/影视")
        with self.assertRaises(ValueError):
            submit_transfer(self.store, None, bad)

    def test_task_keeps_folder_entries_under_upstream_filter(self):
        # Compatibility fixture for v0.8.18 dir_check_and_save_with_adapter:
        # directories are skipped without update_subdir, then matched by it.
        payload = task_payload(self.request)
        entries = (("第一季", True), ("花絮", True), ("第01集.mp4", False))
        eligible = []
        for name, is_directory in entries:
            if is_directory and not payload.get("update_subdir"):
                continue
            expression = payload["update_subdir"] if is_directory else payload["pattern"]
            if re.search(expression, name):
                eligible.append(name)
        self.assertEqual(eligible, ["第一季", "花絮", "第01集.mp4"])
        self.assertFalse(payload.get("update_subdir_resave_mode", True))


if __name__ == "__main__":
    unittest.main()
