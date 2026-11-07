import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from film_share.sender_agent import main, run
from film_share.sender_transport import SenderTransportError


def _job(job_id=1, text="影视更新"):
    return {
        "id": job_id,
        "target_channel": "qq",
        "target_name": "123",
        "target_identifier": "123",
        "text": text,
    }


class FakeClient:
    def __init__(self, jobs=(), finish_error=None):
        self.base_url = "http://127.0.0.1:18679"
        self.jobs = list(jobs)
        self.finish_error = finish_error
        self.next_calls = []
        self.finished = []

    def next_job(self, job_id=None):
        self.next_calls.append(job_id)
        if not self.jobs:
            return None
        job = self.jobs.pop(0)
        if job_id is not None and job["id"] != job_id:
            return None
        return job

    def finish(self, result):
        self.finished.append(dict(result))
        if self.finish_error:
            error, self.finish_error = self.finish_error, None
            raise error
        return {"id": result["id"], "status": result["status"], "last_error": result["error"]}

    def recover(self):
        return []


class FakeQQ:
    sends = []
    exception = None

    def __init__(self, *_args):
        pass

    def send(self, job):
        type(self).sends.append(job["id"])
        if type(self).exception:
            raise type(self).exception


class SenderAgentRunTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.lock_patch = patch.dict(os.environ, {"LOCALAPPDATA": self.temp.name})
        self.lock_patch.start()
        root = Path(self.temp.name)
        self.config_path = root / "sender.json"
        self.config_path.write_text(json.dumps({
            "base_url": "http://127.0.0.1:18679",
            "token": "test-token",
            "outbox_path": str(root / "outcomes.sqlite3"),
            "poll_seconds": 1,
        }), encoding="utf-8")
        FakeQQ.sends = []
        FakeQQ.exception = None

    def tearDown(self):
        self.lock_patch.stop()
        self.temp.cleanup()

    def test_once_claims_and_sends_exactly_one_job(self):
        first = FakeClient([_job(1), _job(2)])
        with patch("film_share.sender_agent.SenderClient", return_value=first), \
             patch("film_share.qq_desktop.QQDesktopSender", FakeQQ):
            self.assertEqual(run(self.config_path, once=True), 0)
        self.assertEqual(first.next_calls, [None])
        self.assertEqual(FakeQQ.sends, [1])
        self.assertEqual([result["id"] for result in first.finished], [1])

    def test_targeted_job_id_is_passed_to_exact_claim(self):
        client = FakeClient([_job(23)])
        with patch("film_share.sender_agent.SenderClient", return_value=client), \
             patch("film_share.qq_desktop.QQDesktopSender", FakeQQ):
            self.assertEqual(run(self.config_path, job_id=23), 0)
        self.assertEqual(client.next_calls, [23])
        self.assertEqual(FakeQQ.sends, [23])

    def test_failed_report_retries_saved_result_without_resending(self):
        first = FakeClient([_job(5)], SenderTransportError("temporarily offline"))
        second = FakeClient([])
        with patch("film_share.sender_agent.SenderClient", side_effect=[first, second]), \
             patch("film_share.qq_desktop.QQDesktopSender", FakeQQ):
            self.assertEqual(run(self.config_path, once=True), 2)
            self.assertEqual(run(self.config_path, once=True), 0)
        self.assertEqual(FakeQQ.sends, [5])
        self.assertEqual(second.finished, [{"id": 5, "status": "sent", "error": ""}])

    def test_interrupted_driver_is_reported_unknown_without_reexecution(self):
        first = FakeClient([_job(9)])
        second = FakeClient([])
        FakeQQ.exception = KeyboardInterrupt("stop")
        with patch("film_share.sender_agent.SenderClient", side_effect=[first, second]), \
             patch("film_share.qq_desktop.QQDesktopSender", FakeQQ):
            with self.assertRaises(KeyboardInterrupt):
                run(self.config_path, once=True)
            FakeQQ.exception = None
            self.assertEqual(run(self.config_path, once=True), 0)
        self.assertEqual(FakeQQ.sends, [9])
        self.assertEqual(second.finished[0]["status"], "unknown")

    def test_targeted_failed_report_is_only_acknowledged_on_restart(self):
        first=FakeClient([_job(15)],SenderTransportError('offline'))
        second=FakeClient([_job(15)])
        FakeQQ.exception=RuntimeError('not sent')
        with patch('film_share.sender_agent.SenderClient',side_effect=[first,second]), patch('film_share.qq_desktop.QQDesktopSender',FakeQQ):
            self.assertEqual(run(self.config_path,job_id=15),2)
            FakeQQ.exception=None
            self.assertEqual(run(self.config_path,job_id=15),2)
        self.assertEqual(FakeQQ.sends,[15])
        self.assertEqual(second.next_calls,[])

    def test_main_forwards_targeted_job_id(self):
        with patch("film_share.sender_agent.run", return_value=0) as mocked:
            self.assertEqual(main(["--config", str(self.config_path), "--once", "--job-id", "23"]), 0)
        mocked.assert_called_once_with(self.config_path, once=True, job_id=23)


if __name__ == "__main__":
    unittest.main()
