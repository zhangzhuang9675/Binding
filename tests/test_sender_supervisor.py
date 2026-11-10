import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from film_share import sender_supervisor
from film_share.sender_transport import AgentInstanceLock


class FakeProcess:
    def __init__(self, pid, exit_code=None):
        self.pid = pid
        self.exit_code = exit_code
        self.terminated = False
        self.killed = False

    def poll(self):
        return self.exit_code

    def terminate(self):
        self.terminated = True
        self.exit_code = 0

    def wait(self, timeout=None):
        return self.exit_code

    def kill(self):
        self.killed = True


class StopAfterWaits:
    def __init__(self, count, status_file):
        self.count = count
        self.status_file = status_file
        self.delays = []
        self.states = []

    def is_set(self):
        return len(self.delays) >= self.count

    def wait(self, seconds):
        self.delays.append(seconds)
        self.states.append(json.loads(self.status_file.read_text(encoding="utf-8")))
        return self.is_set()


class SenderSupervisorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.config = self.root / "space and ' apostrophe" / "sender.json"
        self.config.parent.mkdir()
        self.config.write_text(json.dumps({"base_url": "http://127.0.0.1:18679", "token": "fixture-private-token"}), encoding="utf-8")
        self.status = self.config.with_name("sender-supervisor-status.json")
        self.env = patch.dict(os.environ, {"LOCALAPPDATA": str(self.root)})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def test_child_exit_restarts_with_bounded_backoff_and_keeps_arguments_separate(self):
        stop = StopAfterWaits(4, self.status)
        children = [FakeProcess(10 + index, 7) for index in range(4)]
        launches = []

        def launch(command, **kwargs):
            launches.append((command, kwargs))
            return children[len(launches) - 1]

        with patch("subprocess.Popen", side_effect=launch):
            result = sender_supervisor.supervise(self.config, stop_event=stop, restart_delay=3, max_restart_delay=8)
        self.assertEqual(result, 0)
        self.assertEqual(stop.delays, [3, 6, 8, 8])
        self.assertTrue(all(item["state"] == "restarting" for item in stop.states))
        self.assertEqual(launches[0][0][1:], ["-m", "film_share.sender_agent", "--config", str(self.config.resolve())])
        self.assertEqual(Path(launches[0][1]["cwd"]).resolve(), Path(__file__).resolve().parents[1])
        self.assertFalse(launches[0][1].get("shell", False))
        self.assertFalse(any(child.terminated or child.killed for child in children))
        self.assertEqual(json.loads(self.status.read_text(encoding="utf-8"))["state"], "stopped")
        self.assertNotIn("fixture-private-token", self.status.read_text(encoding="utf-8"))

    def test_running_child_is_reported_without_restarting_until_operator_stops(self):
        stop = StopAfterWaits(2, self.status)
        child = FakeProcess(234)
        with patch("subprocess.Popen", return_value=child) as launch:
            result = sender_supervisor.supervise(self.config, stop_event=stop, poll_seconds=1)
        self.assertEqual(result, 0)
        self.assertEqual(launch.call_count, 1)
        self.assertEqual([item["state"] for item in stop.states], ["running", "running"])
        self.assertEqual(stop.states[-1]["child_pid"], 234)
        self.assertIn("checked_at", stop.states[-1])
        self.assertTrue(child.terminated)
        self.assertFalse(child.killed)

    def test_status_write_retries_transient_windows_access_denied(self):
        self.status.write_text(json.dumps({"state": "old"}), encoding="utf-8")
        original_replace = os.replace
        attempts, delays = [], []
        conflict = PermissionError("status file is temporarily in use")
        conflict.winerror = 5

        def replace_after_conflict(source, target):
            attempts.append((source, target))
            if len(attempts) <= 2:
                self.assertEqual(json.loads(self.status.read_text(encoding="utf-8")), {"state": "old"})
                raise conflict
            original_replace(source, target)

        with patch("film_share.sender_supervisor.os.replace", side_effect=replace_after_conflict), \
             patch("film_share.sender_supervisor.time.sleep", side_effect=delays.append):
            try:
                sender_supervisor._write_status(self.status, "running", FakeProcess(234))
            except PermissionError:
                self.fail("a transient Windows conflict interrupted supervisor status publication")
        status = json.loads(self.status.read_text(encoding="utf-8"))
        self.assertEqual(status["state"], "running")
        self.assertEqual(status["child_pid"], 234)
        self.assertEqual(len(attempts), 3)
        self.assertEqual(len(delays), 2)
        self.assertTrue(all(delay > 0 for delay in delays))
        self.assertLessEqual(sum(delays), 0.5)
        self.assertEqual(list(self.status.parent.glob("*.tmp")), [])

    def test_persistent_status_write_conflict_is_bounded_and_preserves_previous_state(self):
        self.status.write_text(json.dumps({"state": "old"}), encoding="utf-8")
        conflict = PermissionError("status file remains in use")
        conflict.winerror = 5
        with patch("film_share.sender_supervisor.os.replace", side_effect=conflict) as replace, \
             patch("film_share.sender_supervisor.time.sleep") as sleep:
            with self.assertRaises(PermissionError) as raised:
                sender_supervisor._write_status(self.status, "running", FakeProcess(234))
        self.assertIs(raised.exception, conflict)
        self.assertEqual(replace.call_count, 5)
        self.assertEqual(sleep.call_count, 4)
        self.assertLessEqual(sum(call.args[0] for call in sleep.call_args_list), 0.5)
        self.assertEqual(json.loads(self.status.read_text(encoding="utf-8")), {"state": "old"})
        self.assertEqual(list(self.status.parent.glob("*.tmp")), [])

    def test_duplicate_supervisor_never_launches_another_sender(self):
        lock_path = self.root / "Binding" / "sender-supervisor.lock"
        with AgentInstanceLock(lock_path), patch("subprocess.Popen") as launch:
            result = sender_supervisor.supervise(self.config, stop_event=threading.Event())
        self.assertEqual(result, 2)
        launch.assert_not_called()

    def test_invalid_configuration_fails_before_any_process_launch(self):
        self.config.write_text(json.dumps({"base_url": "https://remote.example", "token": "fixture-private-token"}), encoding="utf-8")
        with patch("subprocess.Popen") as launch:
            result = sender_supervisor.supervise(self.config, stop_event=threading.Event())
        self.assertEqual(result, 2)
        launch.assert_not_called()
        status = json.loads(self.status.read_text(encoding="utf-8"))
        self.assertEqual(status["state"], "failed")
        self.assertNotIn("fixture-private-token", self.status.read_text(encoding="utf-8"))

    def test_launch_failure_is_visible_and_sanitized(self):
        with patch("subprocess.Popen", side_effect=OSError("fixture-private-token")):
            result = sender_supervisor.supervise(self.config, stop_event=threading.Event())
        self.assertEqual(result, 2)
        status = self.status.read_text(encoding="utf-8")
        self.assertEqual(json.loads(status)["state"], "failed")
        self.assertNotIn("fixture-private-token", status)


if __name__ == "__main__":
    unittest.main()
