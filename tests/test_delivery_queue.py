import sqlite3
import tempfile
import unittest
from contextlib import closing

from film_share.delivery_queue import DeliveryQueue, ORPHAN_INTERRUPTED_ERROR


class DeliveryQueueTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.queue = DeliveryQueue(self.temp.name + "/web.sqlite3")

    def tearDown(self):
        self.queue.close()
        self.temp.cleanup()

    def test_enqueues_each_enabled_target_and_deduplicates_same_message(self):
        groups = [
            {"id": 1, "name": "QQ群", "channel": "qq", "identifier": "100", "subchannel": "", "enabled": True},
            {"id": 2, "name": "QQ频道", "channel": "qq_channel", "identifier": "guild", "subchannel": "影视", "enabled": True},
            {"id": 3, "name": "停用", "channel": "xiaohongshu", "identifier": "xhs", "subchannel": "", "enabled": False},
        ]
        first = self.queue.enqueue(groups, {"title": "示例剧", "text": "更新到 1 集", "poster_path": "poster.jpg"})
        second = self.queue.enqueue(groups, {"title": "示例剧", "text": "更新到 1 集", "poster_path": "poster.jpg"})
        self.assertEqual(len(first), 2)
        self.assertEqual(second, first)
        self.assertEqual([row["status"] for row in self.queue.list()], ["pending", "pending"])

    def test_subscription_revision_prevents_reusing_an_old_notification_job(self):
        group = {"id": 1, "name": "QQ群", "channel": "qq", "identifier": "100", "subchannel": "", "enabled": True}
        first = self.queue.enqueue([group], {"title": "示例剧", "text": "正文"}, "update:1", subscription_version="1")
        second = self.queue.enqueue([group], {"title": "示例剧", "text": "正文"}, "update:1", subscription_version="2")
        self.assertEqual(len(first), 1)
        self.assertEqual(len(second), 1)
        self.assertNotEqual(first[0]["id"], second[0]["id"])
        self.assertEqual({row["subscription_version"] for row in self.queue.list()}, {"1", "2"})

    def test_xiaohongshu_target_uses_name_without_identifier_and_keeps_legacy_deduplication(self):
        group = {"id": 1, "name": "小红书群", "channel": "xiaohongshu", "subchannel": "", "enabled": True}
        job = self.queue.enqueue([group], {"title": "示例剧", "text": "正文"}, "update:1")[0]
        self.assertEqual(job["target_identifier"], "小红书群")
        self.assertEqual(self.queue.enqueue([group], {"title": "示例剧", "text": "正文"}, "update:1"), [job])
        legacy_group = {**group, "identifier": "old-xhs-id"}
        self.assertEqual(self.queue.enqueue([legacy_group], {"title": "示例剧", "text": "正文"}, "update:1"), [job])

    def test_list_page_filters_and_returns_status_counts(self):
        group = {"id": 1, "name": "QQ群", "channel": "qq", "identifier": "100", "subchannel": "", "enabled": True}
        for number in range(4):
            self.queue.enqueue([group], {"title": f"作品{number}", "text": "正文"}, str(number))
        self.queue.claim(1)
        self.queue.finish(1, "sent")
        page = self.queue.list_page(page=1, page_size=2, query="作品", status="pending")
        self.assertEqual(page["total"], 3)
        self.assertEqual(len(page["items"]), 2)
        self.assertEqual(page["counts"]["sent"], 1)
        self.assertEqual(page["counts"]["pending"], 3)

    def test_status_transitions_increment_attempts_and_preserve_target_snapshot(self):
        job = self.queue.enqueue([{"id": 1, "name": "QQ群", "channel": "qq", "identifier": "100", "subchannel": "", "enabled": True}], {"title": "示例剧", "text": "正文"})[0]
        self.assertEqual(self.queue.claim(job["id"])["status"], "sending")
        failed = self.queue.finish(job["id"], "failed", "窗口未找到")
        self.assertEqual((failed["status"], failed["attempts"], failed["last_error"]), ("failed", 1, "窗口未找到"))
        with self.assertRaisesRegex(ValueError, "失败任务请先显式重试"):
            self.queue.claim(job["id"])
        self.assertEqual(self.queue.get(job["id"])["status"], "failed")
        self.queue.retry_failed(job["id"])
        self.assertEqual(self.queue.claim(job["id"])["status"], "sending")
        sent = self.queue.finish(job["id"], "sent")
        self.assertEqual((sent["status"], sent["attempts"], sent["target_identifier"]), ("sent", 2, "100"))

    def test_finish_retries_same_terminal_outcome_idempotently(self):
        job = self.queue.enqueue([{"id": 1, "name": "QQ群", "channel": "qq", "identifier": "100", "subchannel": "", "enabled": True}], {"title": "示例剧", "text": "正文"})[0]
        self.queue.claim(job["id"])
        first = self.queue.finish(job["id"], "sent", "")
        retry = self.queue.finish(job["id"], "sent", "")
        self.assertEqual(retry, first)
        with self.assertRaises(ValueError):
            self.queue.finish(job["id"], "failed", "late conflicting result")

    def test_failed_job_requires_explicit_retry_and_clears_old_error(self):
        group = {"id": 1, "name": "QQ群", "channel": "qq", "identifier": "100", "subchannel": "", "enabled": True}
        job = self.queue.enqueue([group], {"title": "示例剧", "text": "正文"})[0]
        self.queue.claim(job["id"])
        self.queue.finish(job["id"], "failed", "窗口未找到")
        retried = self.queue.retry_failed(job["id"])
        self.assertEqual((retried["status"], retried["last_error"], retried["attempts"]), ("pending", "", 1))
        with self.assertRaisesRegex(ValueError, "只有发送失败"):
            self.queue.retry_failed(job["id"])

    def test_unknown_job_can_only_be_resolved_by_explicit_reconciliation(self):
        group = {"id": 1, "name": "QQ群", "channel": "qq", "identifier": "100", "subchannel": "", "enabled": True}
        job = self.queue.enqueue([group], {"title": "示例剧", "text": "正文"})[0]
        self.queue.claim(job["id"])
        self.queue.recover_orphans()
        sent = self.queue.reconcile_unknown(job["id"], "sent")
        self.assertEqual(sent["status"], "sent")
        with self.assertRaises(ValueError):
            self.queue.reconcile_unknown(job["id"], "failed")

    def test_recover_orphans_marks_only_sending_unknown_without_retrying(self):
        group = {"id": 1, "name": "QQ群", "channel": "qq", "identifier": "100", "subchannel": "", "enabled": True}
        jobs = [self.queue.enqueue([group], {"title": "测试", "text": str(number)}, str(number))[0] for number in range(5)]
        self.queue.claim(jobs[0]["id"])
        self.queue.claim(jobs[1]["id"])
        self.queue.finish(jobs[1]["id"], "sent")
        self.queue.claim(jobs[2]["id"])
        self.queue.finish(jobs[2]["id"], "failed", "preflight")
        self.queue.claim(jobs[3]["id"])
        recovered = self.queue.recover_orphans()
        self.assertEqual([job["id"] for job in recovered], [jobs[0]["id"], jobs[3]["id"]])
        for job in recovered:
            self.assertEqual((job["status"], job["attempts"], job["last_error"]), ("unknown", 1, ORPHAN_INTERRUPTED_ERROR))
            with self.assertRaises(ValueError):
                self.queue.claim(job["id"])
        self.assertEqual(self.queue.get(jobs[1]["id"])["status"], "sent")
        self.assertEqual(self.queue.get(jobs[2]["id"])["status"], "failed")
        self.assertEqual(self.queue.get(jobs[4]["id"])["status"], "pending")
        self.assertEqual(self.queue.recover_orphans(), [])
        self.assertEqual(self.queue.claim_next()["id"], jobs[4]["id"])

    def test_external_transaction_owns_queue_mutations_and_can_roll_them_back(self):
        group = {"id": 1, "name": "QQ群", "channel": "qq", "identifier": "100", "enabled": True}
        job = self.queue.enqueue([group], {"title": "测试", "text": "正文"})[0]
        with closing(sqlite3.connect(self.queue.path)) as db:
            db.row_factory = sqlite3.Row
            for operation in (lambda: self.queue.claim(job['id'], db=db),
                              lambda: self.queue.claim_next(db=db)):
                db.execute('BEGIN IMMEDIATE')
                self.assertEqual(operation()['status'], 'sending')
                self.assertTrue(db.in_transaction)
                db.rollback()
                self.assertEqual(self.queue.get(job['id'])['status'], 'pending')
            self.queue.claim(job['id'])
            for operation in (lambda: self.queue.finish(job['id'], 'sent', db=db),
                              lambda: self.queue.recover_orphans(db=db)):
                db.execute('BEGIN IMMEDIATE')
                operation()
                self.assertTrue(db.in_transaction)
                db.rollback()
                self.assertEqual(self.queue.get(job['id'])['status'], 'sending')


if __name__ == "__main__":
    unittest.main()
