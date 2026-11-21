import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from film_share import binding_supervisor
from film_share.sender_transport import AgentInstanceLock


class FakeProcess:
    def __init__(self, pid, exit_code=None):
        self.pid = pid
        self.exit_code = exit_code
        self.terminated = False

    def poll(self):
        return self.exit_code

    def terminate(self):
        self.terminated = True
        self.exit_code = 0

    def wait(self, timeout=None):
        return self.exit_code

    def kill(self):
        self.exit_code = -9


class StopAfterWaits:
    def __init__(self, count, status_file):
        self.count = count
        self.status_file = status_file
        self.delays = []

    def is_set(self):
        return len(self.delays) >= self.count

    def wait(self, seconds):
        self.delays.append(seconds)
        return self.is_set()


class BindingSupervisorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.data = self.root / "data"
        self.status = self.data / "binding-supervisor-status.json"
        self.env = patch.dict(os.environ, {"LOCALAPPDATA": str(self.root)})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def test_healthy_existing_service_is_adopted_without_launching_duplicate(self):
        stop = StopAfterWaits(2, self.status)
        with patch("film_share.binding_supervisor._health", return_value=True), \
             patch("film_share.binding_supervisor.subprocess.Popen") as launch:
            result = binding_supervisor.supervise("127.0.0.1", 18679, self.data,
                                                  stop_event=stop, poll_seconds=1)
        self.assertEqual(result, 0)
        launch.assert_not_called()
        self.assertEqual(json.loads(self.status.read_text(encoding="utf-8"))["state"], "stopped")

    def test_child_exit_restarts_with_bounded_backoff(self):
        stop = StopAfterWaits(4, self.status)
        children = [FakeProcess(10 + index, 7) for index in range(4)]
        launches = []

        def launch(command, **kwargs):
            launches.append((command, kwargs))
            return children[len(launches) - 1]

        with patch("film_share.binding_supervisor._health", return_value=False), \
             patch("film_share.binding_supervisor.subprocess.Popen", side_effect=launch):
            result = binding_supervisor.supervise("127.0.0.1", 18679, self.data,
                                                  stop_event=stop, restart_delay=3,
                                                  max_restart_delay=8)
        self.assertEqual(result, 0)
        self.assertEqual(stop.delays, [3, 6, 8, 8])
        self.assertEqual(launches[0][0][1:5], ["-m", "film_share", "start", "--host"])
        self.assertEqual(json.loads(self.status.read_text(encoding="utf-8"))["state"], "stopped")

    def test_duplicate_supervisor_does_not_launch_child(self):
        lock_path = self.root / "Binding" / "binding-supervisor.lock"
        with AgentInstanceLock(lock_path), patch("film_share.binding_supervisor.subprocess.Popen") as launch:
            result = binding_supervisor.supervise("127.0.0.1", 18679, self.data,
                                                  stop_event=threading.Event())
        self.assertEqual(result, 2)
        launch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
