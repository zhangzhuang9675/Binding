import tempfile
import unittest

from film_share.delivery_queue import DeliveryQueue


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

    def test_status_transitions_increment_attempts_and_preserve_target_snapshot(self):
        job = self.queue.enqueue([{"id": 1, "name": "QQ群", "channel": "qq", "identifier": "100", "subchannel": "", "enabled": True}], {"title": "示例剧", "text": "正文"})[0]
        self.assertEqual(self.queue.claim(job["id"])["status"], "sending")
        failed = self.queue.finish(job["id"], "failed", "窗口未找到")
        self.assertEqual((failed["status"], failed["attempts"], failed["last_error"]), ("failed", 1, "窗口未找到"))
        self.assertEqual(self.queue.claim(job["id"])["status"], "sending")
        sent = self.queue.finish(job["id"], "sent")
        self.assertEqual((sent["status"], sent["attempts"], sent["target_identifier"]), ("sent", 2, "100"))


if __name__ == "__main__":
    unittest.main()
