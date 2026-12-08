import sqlite3
import tempfile
import unittest
from pathlib import Path

from film_share.episodes import missing_pattern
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
        self.assertTrue({"service", "fingerprint", "account_fingerprint", "task_key", "work_key", "resource_id",
                         "drive", "account", "share_url", "save_path", "confirmed_at"} <= columns)
        first = self.links.fingerprint("quark", "quark-main", self.task["shareurl"], "/影视//示例剧/")
        second = self.links.fingerprint("quark", "quark-main", self.task["shareurl"], "/影视/示例剧")
        self.assertEqual(first, second)
        self.assertNotEqual(first, self.links.fingerprint("baidu", "quark-main", self.task["shareurl"], "/影视/示例剧"))

    def test_legacy_schema_gets_account_identity_column(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "web.sqlite3")
            db = sqlite3.connect(path)
            try:
                db.execute('''CREATE TABLE transfer_task_links (
                    id INTEGER PRIMARY KEY, service TEXT NOT NULL, fingerprint TEXT NOT NULL,
                    task_key TEXT NOT NULL, work_key TEXT NOT NULL, resource_id INTEGER NOT NULL,
                    drive TEXT NOT NULL, account TEXT NOT NULL, share_url TEXT NOT NULL,
                    save_path TEXT NOT NULL, confirmed_at TEXT NOT NULL DEFAULT ''
                )''')
                db.commit()
            finally:
                db.close()
            TransferLinks(path, self.credentials, lambda: [])
            with WebStore(path) as store:
                columns = {row['name'] for row in store.db.execute('PRAGMA table_info(transfer_task_links)')}
            self.assertIn('account_fingerprint', columns)

    def test_source_only_candidate_requires_review_and_is_redacted(self):
        resource = {"id": 7, "work_key": "work:0123456789abcdef01234567",
                    "quark_url": self.task["shareurl"], "baidu_url": ""}
        candidates = self.links.candidates(resource["work_key"], resource, [self.task], [], [])
        self.assertEqual(len(candidates), 1)
        candidate = candidates[0]
        self.assertEqual(candidate["match_reason"], "source_url")
        self.assertTrue(candidate["needs_review"])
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

    def test_confirmed_task_requires_review_when_registration_start_changes(self):
        work_key = "work:0123456789abcdef01234567"
        source = {"drive": "quark", "url": self.task["shareurl"], "start_episode": 12}
        resource = {"id": 7, "work_key": work_key, "source_links": [source]}
        self.task["pattern"] = missing_pattern([], 1, start_episode=12)
        self.links.confirm(7, work_key, self.task, self.links.task_key(self.task))
        candidate, = self.links.candidates(work_key, resource, [self.task], [], [])
        self.assertFalse(candidate["needs_review"])
        self.assertEqual(candidate["start_episode"], 12)
        for changed in (15, None):
            source["start_episode"] = changed
            candidate, = self.links.candidates(work_key, resource, [self.task], [], [])
            self.assertTrue(candidate["needs_review"])
            self.assertEqual(candidate["review_reason"], "start_episode_mismatch")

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

    def test_changed_account_identity_requires_review_for_old_confirmation(self):
        resource = {"id": 7, "work_key": "work:0123456789abcdef01234567",
                    "quark_url": self.task["shareurl"]}
        data = {"accounts": [{"name": "quark-main", "drive_type": "quark", "cookie": "OLD"}],
                "tasklist": [self.task]}
        self.links.task_reader = lambda: data
        self.links.confirm(7, resource["work_key"], self.task, TransferLinks.task_key(self.task))
        data["accounts"][0]["cookie"] = "NEW"
        candidates = self.links.candidates(resource["work_key"], resource, data, [], [])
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


    def test_source_and_matching_account_can_match_automatically(self):
        resource = {"work_key": "work:0123456789abcdef01234567",
                    "quark_url": self.task["shareurl"], "quark_account": "quark-main"}
        candidate = self.links.candidates(resource["work_key"], resource, [self.task], [], [])[0]
        self.assertFalse(candidate["needs_review"])
        self.assertEqual(candidate["match_reason"], "source_and_account")

    def test_different_account_with_same_source_requires_review(self):
        resource = {"work_key": "work:0123456789abcdef01234567",
                    "quark_url": self.task["shareurl"], "quark_account": "another-account"}
        candidate = self.links.candidates(resource["work_key"], resource, [self.task], [], [])[0]
        self.assertTrue(candidate["needs_review"])

    def test_dual_drive_exact_candidates_are_not_ambiguous(self):
        resource = {"work_key": "work:0123456789abcdef01234567",
                    "quark_url": self.task["shareurl"], "baidu_url": "https://pan.baidu.com/s/source"}
        baidu = {"taskname": "示例剧百度", "account_name": "baidu-main",
                 "shareurl": resource["baidu_url"], "savepath": self.task["savepath"]}
        folders = [{"drive": "quark", "account": "quark-main", "path": self.task["savepath"]},
                   {"drive": "baidu", "account": "baidu-main", "path": baidu["savepath"]}]
        candidates = self.links.candidates(resource["work_key"], resource, [self.task, baidu], folders, [])
        self.assertEqual({item["drive"] for item in candidates}, {"quark", "baidu"})
        self.assertTrue(all(not item["needs_review"] for item in candidates))

    def test_confirmed_drive_does_not_hide_other_drive(self):
        resource = {"work_key": "work:0123456789abcdef01234567",
                    "quark_url": self.task["shareurl"], "baidu_url": "https://pan.baidu.com/s/source"}
        self.links.confirm(7, resource["work_key"], self.task, TransferLinks.task_key(self.task))
        baidu = {"taskname": "示例剧百度", "account_name": "baidu-main",
                 "shareurl": resource["baidu_url"], "savepath": self.task["savepath"]}
        folders = [{"drive": "baidu", "account": "baidu-main", "path": baidu["savepath"]}]
        candidates = self.links.candidates(resource["work_key"], resource, [self.task, baidu], folders, [])
        self.assertEqual({item["drive"] for item in candidates}, {"quark", "baidu"})
        self.assertTrue(all(not item["needs_review"] for item in candidates))

    def test_current_confirmation_does_not_hide_stale_relation(self):
        resource = {"work_key": "work:0123456789abcdef01234567", "quark_url": self.task["shareurl"]}
        self.links.confirm(7, resource["work_key"], self.task, TransferLinks.task_key(self.task))
        older = {**self.task, "savepath": "/影视/旧目录"}
        self.links.task_reader = lambda: [self.task, older]
        self.links.confirm(8, resource["work_key"], older, TransferLinks.task_key(older))
        candidates = self.links.candidates(resource["work_key"], resource, [self.task], [], [])
        self.assertEqual(len(candidates), 2)
        self.assertTrue(all(item["needs_review"] for item in candidates))
        self.assertIn("confirmed_stale", [item["match_reason"] for item in candidates])

    def test_confirmed_task_still_resolves_after_resource_source_changes(self):
        resource = {"work_key": "work:0123456789abcdef01234567", "quark_url": self.task["shareurl"]}
        self.links.confirm(7, resource["work_key"], self.task, TransferLinks.task_key(self.task))
        resource["quark_url"] = "https://pan.quark.cn/s/replacement"
        candidates = self.links.candidates(resource["work_key"], resource, [self.task], [], [])
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["index"], 0)
        self.assertEqual(candidates[0]["match_reason"], "confirmed")
        self.assertFalse(candidates[0]["needs_review"])


if __name__ == "__main__":
    unittest.main()
