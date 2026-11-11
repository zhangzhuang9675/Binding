import tempfile
import unittest
from pathlib import Path

from film_share.transfer_links import TransferLinks
from film_share.web_store import WebStore


class TransferLinksTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.temp.name) / "web.sqlite3")
        self.credentials = lambda: ("https://cas.example", "private-token")
        self.task = {
            "taskname": "示例剧",
            "account_name": "quark-main",
            "shareurl": "https://pan.quark.cn/s/source",
            "savepath": "/影视/示例剧",
            "cookie": "SECRET COOKIE",
            "token": "SECRET TOKEN",
        }
        self.links = TransferLinks(self.path, self.credentials, lambda: [self.task])

    def tearDown(self):
        self.temp.cleanup()

    def test_creates_binding_table_and_fingerprints_controlled_fields(self):
        with WebStore(self.path) as store:
            columns = {row["name"] for row in store.db.execute("PRAGMA table_info(transfer_task_links)")}
        self.assertTrue({"service", "fingerprint", "task_key", "work_key", "resource_id",
                         "drive", "account", "share_url", "save_path", "confirmed_at"} <= columns)
        first = self.links.fingerprint("quark", "quark-main", self.task["shareurl"], "/影视//示例剧/")
        second = self.links.fingerprint("quark", "quark-main", self.task["shareurl"], "/影视/示例剧")
        self.assertEqual(first, second)
        self.assertNotEqual(first, self.links.fingerprint("baidu", "quark-main", self.task["shareurl"], "/影视/示例剧"))

    def test_exact_source_and_path_produces_redacted_candidate(self):
        resource = {"id": 7, "work_key": "work:0123456789abcdef01234567",
                    "quark_url": self.task["shareurl"], "baidu_url": ""}
        candidates = self.links.candidates(resource["work_key"], resource, [self.task], [], [])
        self.assertEqual(len(candidates), 1)
        candidate = candidates[0]
        self.assertEqual(candidate["match_reason"], "source_url")
        self.assertFalse(candidate["needs_review"])
        self.assertEqual(candidate["drive"], "quark")
        self.assertEqual(candidate["path"], "/影视/示例剧")
        self.assertNotIn("cookie", candidate)
        self.assertNotIn("token", candidate)
        self.assertNotIn("SECRET", repr(candidate))

    def test_two_exact_candidates_are_marked_for_review(self):
        second = {**self.task, "taskname": "示例剧备份", "savepath": "/影视/示例剧-备份"}
        resource = {"id": 7, "work_key": "work:0123456789abcdef01234567",
                    "quark_url": self.task["shareurl"], "baidu_url": ""}
        candidates = self.links.candidates(resource["work_key"], resource, [self.task, second], [], [])
        self.assertEqual(len(candidates), 2)
        self.assertTrue(all(item["needs_review"] for item in candidates))

    def test_confirm_rejects_stale_task_key_and_persists_current_relation(self):
        resource = {"id": 7, "work_key": "work:0123456789abcdef01234567",
                    "quark_url": self.task["shareurl"], "baidu_url": ""}
        current_key = TransferLinks.task_key(self.task)
        with self.assertRaises(ValueError):
            self.links.confirm(resource["id"], resource["work_key"], self.task, "stale")
        saved = self.links.confirm(resource["id"], resource["work_key"], self.task, current_key)
        self.assertEqual(saved["task_key"], current_key)
        self.assertEqual(saved["work_key"], resource["work_key"])
        self.assertNotIn("cookie", saved)

    def test_confirmed_current_task_is_returned_once_with_current_index(self):
        resource = {"id": 7, "work_key": "work:0123456789abcdef01234567",
                    "quark_url": self.task["shareurl"]}
        self.links.confirm(7, resource["work_key"], self.task, TransferLinks.task_key(self.task))
        candidates = self.links.candidates(resource["work_key"], resource, [self.task], [], [])
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["index"], 0)
        self.assertEqual(candidates[0]["match_reason"], "confirmed")
        self.assertFalse(candidates[0]["needs_review"])

    def test_changed_current_task_version_requires_review(self):
        resource = {"id": 7, "work_key": "work:0123456789abcdef01234567",
                    "quark_url": self.task["shareurl"]}
        self.links.confirm(7, resource["work_key"], self.task, TransferLinks.task_key(self.task))
        changed = {**self.task, "taskname": "示例剧（规则已更新）"}
        candidates = self.links.candidates(resource["work_key"], resource, [changed], [], [])
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["match_reason"], "confirmed_stale")
        self.assertTrue(candidates[0]["needs_review"])

    def test_confirm_rejects_removed_task(self):
        self.links.task_reader = lambda: []
        with self.assertRaises(ValueError):
            self.links.confirm(7, "work:0123456789abcdef01234567", self.task,
                               TransferLinks.task_key(self.task))

    def test_wrong_explicit_drive_never_matches_source_from_another_drive(self):
        resource = {"id": 7, "work_key": "work:0123456789abcdef01234567",
                    "quark_url": self.task["shareurl"], "baidu_url": ""}
        self.assertEqual(self.links.candidates(resource["work_key"], resource,
                         [{**self.task, "drive": "baidu"}], [], []), [])

    def test_exact_submission_and_confirmed_folder_can_match_replaced_source(self):
        work_key = "work:0123456789abcdef01234567"
        resource = {"id": 7, "work_key": work_key, "quark_url": "https://pan.quark.cn/s/new"}
        submission = {"work_key": work_key, "drive": "quark", "account": "quark-main",
                      "save_path": self.task["savepath"], "source_url": self.task["shareurl"]}
        candidates = self.links.candidates(work_key, resource, [self.task], [], [submission])
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["match_reason"], "submission")
        folders = [{"drive": "quark", "account": "quark-main", "path": self.task["savepath"]}]
        candidates = self.links.candidates(work_key, resource, [self.task], folders, [])
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["match_reason"], "confirmed_folder")

    def test_submission_target_can_match_when_source_url_changed(self):
        work_key = "work:0123456789abcdef01234567"
        resource = {"id": 7, "work_key": work_key, "quark_url": "https://pan.quark.cn/s/new"}
        submission = {"work_key": work_key, "drive": "quark", "account": "quark-main",
                      "save_path": self.task["savepath"], "source_url": "https://pan.quark.cn/s/old"}
        changed = {**self.task, "shareurl": "https://pan.quark.cn/s/new"}
        candidates = self.links.candidates(work_key, resource, [changed], [], [submission])
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["match_reason"], "submission")

    def test_confirmed_current_relation_wins_over_unconfirmed_candidate(self):
        resource = {"id": 7, "work_key": "work:0123456789abcdef01234567",
                    "quark_url": self.task["shareurl"]}
        self.links.confirm(7, resource["work_key"], self.task, TransferLinks.task_key(self.task))
        other = {**self.task, "taskname": "备份任务", "savepath": "/影视/备份"}
        candidates = self.links.candidates(resource["work_key"], resource, [self.task, other], [], [])
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["match_reason"], "confirmed")
        self.assertFalse(candidates[0]["needs_review"])


if __name__ == "__main__":
    unittest.main()
