import tempfile
import unittest

from film_share.web_services import WebApp


class SenderStateTests(unittest.TestCase):
    def test_channel_capabilities_and_qq_success_record_are_separate(self):
        with tempfile.TemporaryDirectory() as directory:
            app = WebApp(directory)
            try:
                state = app.state()
                self.assertTrue(state["capabilities"]["qq_group_text_sending"])
                self.assertFalse(state["capabilities"]["qq_channel_sending"])
                self.assertFalse(state["capabilities"]["xiaohongshu_group_sending"])
                self.assertFalse(state["sender_agent"]["paired"])
                self.assertIsNone(state["sender_agent"]["qq_last_sent_at"])

                token = app.pair_sender_agent()["token"]
                paired = app.state()
                self.assertTrue(paired["sender_agent"]["paired"])
                self.assertNotIn(token, str(paired))
                self.assertIsNone(paired["sender_agent"]["qq_last_sent_at"])

                group = app.save_group({"channel": "qq", "identifier": "123", "name": "123", "enabled": True})
                job = app.delivery_enqueue({"group_ids": [group["id"]], "message": {"title": "测试", "text": "测试正文"}})[0]
                self.assertIsNone(app.state()["sender_agent"]["qq_last_sent_at"])
                app.deliveries.claim(job["id"])
                app.deliveries.finish(job["id"], "unknown", "等待核对")
                self.assertIsNone(app.state()["sender_agent"]["qq_last_sent_at"])

                confirmed = app.delivery_enqueue({"group_ids": [group["id"]], "operation_id": "second", "message": {"title": "测试", "text": "已核对正文"}})[0]
                app.deliveries.claim(confirmed["id"])
                sent = app.deliveries.finish(confirmed["id"], "sent")
                self.assertEqual(app.state()["sender_agent"]["qq_last_sent_at"], sent["updated_at"])
            finally:
                app.deliveries.close()


if __name__ == "__main__":
    unittest.main()
