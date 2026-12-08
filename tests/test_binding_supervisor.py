from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
import tempfile
import threading
import unittest
import time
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
             patch("film_share.binding_supervisor.ProcessJob") as launch:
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
             patch("film_share.binding_supervisor.ProcessJob") as job:
            job.return_value.popen.side_effect = launch
            result = binding_supervisor.supervise("127.0.0.1", 18679, self.data,
                                                  stop_event=stop, restart_delay=3,
                                                  max_restart_delay=8)
        self.assertEqual(result, 0)
        self.assertEqual(job.return_value.close.call_count, 4)
        self.assertEqual(stop.delays, [3, 6, 8, 8])
        self.assertEqual(launches[0][0][1:5], ["-m", "film_share", "start", "--host"])
        self.assertEqual(json.loads(self.status.read_text(encoding="utf-8"))["state"], "stopped")

    def exercise_stop(self, *, external, previous_request=False):
        stop = threading.Event()
        child = FakeProcess(99)
        if previous_request:
            self.data.mkdir()
            self.status.with_name(f".{self.status.name}.{'0' * 32}.stop").touch()
        with patch.object(binding_supervisor, "_health", return_value=external), \
             patch.object(binding_supervisor, "ProcessJob") as job:
            job.return_value.popen.return_value = child
            owner = threading.Thread(target=binding_supervisor.supervise,
                args=("127.0.0.1", 18679, self.data), kwargs={"stop_event": stop})
            owner.start()
            try:
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    if self.status.exists():
                        status = json.loads(self.status.read_text(encoding="utf-8"))
                        if status["state"] in ("monitoring", "running"):
                            break
                    time.sleep(.02)
                else:
                    self.fail("Supervisor did not become ready")
                with redirect_stdout(io.StringIO()) as output:
                    result = binding_supervisor.stop_supervisor("127.0.0.1", 18679, self.data, timeout=3)
                self.assertEqual(result, 1 if external else 0, output.getvalue())
            finally:
                stop.set()
                owner.join(timeout=5)
            self.assertFalse(owner.is_alive())
            if external:
                job.assert_not_called()
                self.assertIn("另行启动", output.getvalue())
            else:
                self.assertTrue(child.terminated)
                job.return_value.close.assert_called_once()
                job.return_value.popen.assert_called_once()
            status = json.loads(self.status.read_text(encoding="utf-8"))
            self.assertEqual(status["state"], "stopped")
            self.assertFalse(binding_supervisor._request_path(self.status, status["session"]).exists())

    def test_stop_targets_current_run_and_external_requests_do_not_survive_restart(self):
        self.exercise_stop(external=False, previous_request=True)

    def test_stop_explains_existing_external_service_and_never_terminates_it(self):
        self.exercise_stop(external=True)

    def test_stop_handles_missing_or_unmanaged_status_without_using_stored_pids(self):
        with patch.object(binding_supervisor, "_health", return_value=False), \
             redirect_stdout(io.StringIO()):
            self.assertEqual(binding_supervisor.stop_supervisor("127.0.0.1", 18679, self.data), 0)
        self.data.mkdir()
        self.status.write_text(json.dumps({"state": "running", "child_pid": 1}), encoding="utf-8")
        with redirect_stderr(io.StringIO()):
            self.assertEqual(binding_supervisor.stop_supervisor("127.0.0.1", 18679, self.data), 2)
        self.assertEqual(list(self.data.iterdir()), [self.status])

    def test_duplicate_supervisor_does_not_launch_child(self):
        lock_path = self.root / "Binding" / "binding-supervisor.lock"
        with AgentInstanceLock(lock_path), patch("film_share.binding_supervisor.ProcessJob") as launch:
            result = binding_supervisor.supervise("127.0.0.1", 18679, self.data,
                                                  stop_event=threading.Event())
        self.assertEqual(result, 2)
        launch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
