import json
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import Mock, patch

from film_share.project_sender import ProjectSender
from film_share.sender_agent import _AgentHealth, _sender_health_session
from film_share.sender_transport import SenderTokenRejected


class ProjectSenderTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "sender.json"
        self.sender = ProjectSender(self.path, lambda token: token == "paired", lambda: {"online": False})
        self.sender.windows = True
        self.addCleanup(self.sender.close)

    def config(self, port=18679):
        self.path.write_text(json.dumps({"base_url": f"http://localhost:{port}", "token": "paired"}),
                             encoding="utf-8")

    def test_watches_for_first_pairing_and_closes_owned_tree(self):
        job = Mock()
        job.popen.return_value.poll.return_value = None
        with patch("film_share.project_sender.ProcessJob", return_value=job), \
             patch.dict("os.environ", {"BINDING_SENDER_CONFIG": str(self.path), "BINDING_SENDER_AUTOSTART": "1"}), \
             patch.object(self.sender.stopping, "wait") as wait:
            def step(_interval):
                if wait.call_count == 1:
                    job.popen.assert_not_called()
                    self.config()
                if wait.call_count == 3:
                    self.sender.stopping.set()
                return self.sender.stopping.is_set()
            wait.side_effect = step
            self.sender.attach(18679)
            self.sender.monitor.join(timeout=5)
            self.assertFalse(self.sender.monitor.is_alive())
            job.popen.assert_called_once()
            self.sender.close()
            job.close.assert_called_once()
            job.popen.return_value.wait.assert_called_once()

    def test_skip_keeps_manual_start_but_requires_this_project_port(self):
        self.config(port=24001)
        with patch.dict("os.environ", {"BINDING_SENDER_CONFIG": str(self.path), "BINDING_SENDER_AUTOSTART": "0"}), \
             patch("film_share.project_sender.ProcessJob") as factory:
            self.sender.attach(24002)
            self.assertIsNone(self.sender.monitor)
            with self.assertRaisesRegex(ValueError, "端口不一致"):
                self.sender.start()
            factory.assert_not_called()
            self.config(port=24002)
            self.assertTrue(self.sender.start()["started"])

    def test_docker_server_leaves_the_desktop_to_its_host(self):
        self.sender.windows = False
        self.sender.attach(18679)
        with self.assertRaisesRegex(ValueError, "Windows 宿主机"):
            self.sender.start()
        self.assertIsNone(self.sender.monitor)

    def test_rejected_pairing_releases_the_worker_for_supervised_restart(self):
        client = Mock(instance_id="test-worker")
        client.heartbeat.side_effect = SenderTokenRejected("expired")
        with self.assertRaises(SenderTokenRejected):
            with _AgentHealth(client, self.path.with_name("status.json"), 1):
                self.fail("an unauthorized worker must not claim a job")
        client.heartbeat.assert_called_once()

    def test_rapid_restart_releases_only_previous_instance_of_this_project(self):
        status_file = self.path.with_name("status.json")
        client = Mock(base_url="http://127.0.0.1:18679")
        stopped = []
        client.heartbeat.side_effect = lambda state: stopped.append(client.instance_id) if state == "stopped" else None
        def connect(path):
            client.instance_id = str(uuid.uuid4())
            with _sender_health_session(path, client, status_file, 1):
                return client.instance_id
        with patch.dict("os.environ", {"LOCALAPPDATA": str(self.path.parent), "BINDING_PROJECT_SENDER": "1"}), \
             patch("film_share.sender_agent._AgentHealth"):
            first = connect(self.path)
            second = connect(self.path)
            third = connect(self.path.with_name("other.json"))
        self.assertEqual(stopped, [first])
        self.assertEqual(len({first, second, third}), 3)
