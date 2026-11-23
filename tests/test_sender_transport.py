import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError

from film_share.sender_transport import (
    AgentInstanceLock,
    INTERRUPTED_ERROR,
    OutcomeConflict,
    OutcomeOutbox,
    SenderClient,
    SenderInstanceBusy,
    SenderTransportError,
    SenderLeaseLost,
    SenderOutcomeConflict,
    normalize_base_url,
)


@contextmanager
def server(handler):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    worker = threading.Thread(target=httpd.serve_forever, daemon=True)
    worker.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_port}"
    finally:
        httpd.shutdown()
        httpd.server_close()
        worker.join()


class QuietHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def respond(self, value, status=200):
        body = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class SenderClientTests(unittest.TestCase):
    def test_explicit_authorization_rejections_are_distinguished_from_network_errors(self):
        statuses=[401,409]
        class Handler(QuietHandler):
            def do_POST(self):
                # Drain the heartbeat before closing the HTTP/1.0 response;
                # unread request data can trigger Windows WSAECONNABORTED and
                # turn this authorization test into a transport race.
                self.rfile.read(int(self.headers.get('Content-Length', '0')))
                self.respond({'error':'private-server-detail'},statuses.pop(0))
        with server(Handler) as base:
            client=SenderClient(base,'example-only')
            client.instance_id='instance-123'
            for _ in range(2):
                with self.assertRaises(SenderLeaseLost) as caught:
                    client.heartbeat('sending',8)
                self.assertNotIn('private-server-detail',str(caught.exception))

    def test_recover_posts_authenticated_empty_body_and_validates_ids(self):
        captured = []
        class Handler(QuietHandler):
            def do_POST(self):
                captured.append((self.path, self.headers.get("Authorization"), json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                self.respond({"recovered": [8, 9]})
        with server(Handler) as base:
            self.assertEqual(SenderClient(base, "example-only").recover(), [8, 9])
        self.assertEqual(captured, [("/api/agent/recover", "Bearer example-only", {})])
        for invalid in ({}, {"recovered": None}, {"recovered": [True]}, {"recovered": [0]}, {"recovered": [8, 8]}, {"recovered": ["8"]}):
            with self.subTest(value=invalid), patch.object(SenderClient, "_request", return_value=invalid):
                with self.assertRaises(SenderTransportError):
                    SenderClient("http://127.0.0.1:18679", "example-only").recover()

    def test_rejects_non_local_and_ambiguous_urls_before_network(self):
        for value in (
            "https://example.com", "http://127.0.0.1.evil", "http://127.1:18679",
            "http://user:secret@localhost:18679", "http://localhost:18679/path",
            "http://localhost:18679?token=secret", "http://localhost:18679#fragment",
            "http://localhost:", "http://localhost:0", "http://localhost:65536",
            "file://localhost/", "http://localhost\\@example.com", " http://localhost",
            "http://localhost\n:18679", "http://[::1]:18679", "http://localhost/?",
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                SenderClient(value, "example-only")
        self.assertEqual(normalize_base_url("http://LOCALHOST:18679/"), "http://127.0.0.1:18679")

    def test_request_uses_bearer_and_utf8_body_without_system_proxy(self):
        received = []
        class Handler(QuietHandler):
            def do_GET(self):
                received.append((self.path, self.headers.get("Authorization"), None))
                self.respond({"job": {"id": 8, "target_channel": "qq", "target_name": "123",
                                      "target_identifier": "123", "text": "中文测试"}})

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                received.append((self.path, self.headers.get("Authorization"), payload))
                self.respond({"id": payload["id"], "status": payload["status"], "last_error": payload["error"]})

        with server(Handler) as base, patch.dict("os.environ", {"http_proxy": "http://127.0.0.1:1", "NO_PROXY": "", "no_proxy": ""}):
            client = SenderClient(base, "example-only")
            self.assertEqual(client.next_job()["text"], "中文测试")
            self.assertEqual(client.finish({"id": 8, "status": "failed", "error": "窗口关闭"})["status"], "failed")
        self.assertEqual(received, [
            ("/api/agent/next", "Bearer example-only", None),
            ("/api/agent/finish", "Bearer example-only", {"id": 8, "status": "failed", "error": "窗口关闭"}),
        ])

    def test_redirect_is_never_followed_or_leaked_in_error(self):
        target_requests = []
        class Target(QuietHandler):
            def do_GET(self):
                target_requests.append(self.headers.get("Authorization"))
                self.respond({"job": None})
        with server(Target) as target:
            class Redirect(QuietHandler):
                def do_GET(self):
                    self.send_response(302)
                    self.send_header("Location", target + "/private?token=server-private")
                    self.end_headers()
            with server(Redirect) as base:
                with self.assertRaises(SenderTransportError) as caught:
                    SenderClient(base, "bearer-private").next_job()
        self.assertEqual(target_requests, [])
        self.assertNotIn("server-private", str(caught.exception))
        self.assertNotIn("bearer-private", str(caught.exception))

    def test_network_errors_do_not_expose_credentials_or_exception_text(self):
        class BrokenOpener:
            def open(self, *_args, **_kwargs):
                raise URLError("token-and-private-path")
        client = SenderClient("http://localhost:18679", "bearer-private", opener=BrokenOpener())
        with self.assertRaises(SenderTransportError) as caught:
            client.next_job()
        self.assertNotIn("token-and-private-path", str(caught.exception))
        self.assertNotIn("bearer-private", str(caught.exception))
        self.assertNotIn("bearer-private", repr(client))

    def test_server_rejection_body_is_not_in_error(self):
        class Handler(QuietHandler):
            def do_GET(self):
                self.respond({"error": "private-cookie-and-token"}, 401)
        with server(Handler) as base:
            with self.assertRaises(SenderTransportError) as caught:
                SenderClient(base, "example-only").next_job()
        self.assertNotIn("private-cookie-and-token", str(caught.exception))

    def test_finish_does_not_acknowledge_mismatched_result(self):
        class Handler(QuietHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.respond({"id": 91, "status": "failed", "last_error": ""})
        with server(Handler) as base:
            with self.assertRaises(SenderTransportError):
                SenderClient(base, "example-only").finish({"id": 91, "status": "sent", "error": ""})

    def test_finish_marks_server_state_conflict_for_outbox_quarantine(self):
        class Handler(QuietHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.respond({"error": "private queue state"}, 400)
        with server(Handler) as base:
            with self.assertRaises(SenderOutcomeConflict):
                SenderClient(base, "example-only").finish({"id": 91, "status": "unknown", "error": INTERRUPTED_ERROR})

    def test_malformed_jobs_are_rejected(self):
        responses = [{}, {"job": []}, {"job": {"id": True}}, {"job": {"id": 1, "target_channel": "qq", "target_name": "123"}}]
        class Handler(QuietHandler):
            def do_GET(self):
                self.respond(responses.pop(0))
        with server(Handler) as base:
            client = SenderClient(base, "example-only")
            for _ in range(4):
                with self.assertRaises(SenderTransportError):
                    client.next_job()

    def test_xiaohongshu_job_can_omit_identifier_and_is_normalized_to_name(self):
        with patch.object(SenderClient, "_request", return_value={
                "job": {"id": 8, "target_channel": "xiaohongshu", "target_name": "小红书群", "text": "正文"}}):
            job = SenderClient("http://localhost:18679", "example-only").next_job()
        self.assertEqual(job["target_identifier"], "小红书群")

    def test_heartbeat_records_owner_and_validates_acknowledgment(self):
        captured=[]
        class Handler(QuietHandler):
            def do_POST(self):
                captured.append((self.path,self.headers.get('X-Binding-Agent-ID'),json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
                self.respond({'ok':True})
        with server(Handler) as base:
            client=SenderClient(base,'example-only')
            client.instance_id='instance-123'
            self.assertEqual(client.heartbeat('sending',8),{'ok':True})
        self.assertEqual(captured,[('/api/agent/heartbeat','instance-123',{'instance_id':'instance-123','state':'sending','job_id':8})])
        with patch.object(SenderClient,'_request',return_value={'ok':'yes'}):
            with self.assertRaises(SenderTransportError):
                client.heartbeat('idle')

    def test_rejects_invalid_poster_types_before_driver_receives_job(self):
        job={'id':1,'target_channel':'qq','target_name':'123','target_identifier':'123','text':'test','poster_path':['wrong']}
        with patch.object(SenderClient,'_request',return_value={'job':job}):
            with self.assertRaises(SenderTransportError):
                SenderClient('http://localhost:18679','example-only').next_job()

    def test_targeted_claim_uses_exact_id_and_rejects_other_returned_job(self):
        requests = []
        class Handler(QuietHandler):
            def do_GET(self):
                requests.append(self.path)
                self.respond({"job": {"id": 23, "target_channel": "qq", "target_name": "123",
                                      "target_identifier": "123", "text": "test"}})
        with server(Handler) as base:
            client = SenderClient(base, "example-only")
            self.assertEqual(client.next_job(23)["id"], 23)
            with self.assertRaises(SenderTransportError):
                client.next_job(24)
            for value in (0, -1, True, "23"):
                with self.assertRaises(ValueError):
                    client.next_job(value)
        self.assertEqual(requests, ["/api/agent/next?job_id=23", "/api/agent/next?job_id=24"])


class OutcomeOutboxTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "outcomes.sqlite3"

    def tearDown(self):
        self.temp.cleanup()

    def test_failed_report_survives_reopen_and_retries_the_same_outcome_only(self):
        result = {"id": 5, "status": "sent", "error": ""}
        received = []
        class Client:
            def finish(self, outcome):
                received.append(dict(outcome))
                if len(received) == 1:
                    raise SenderTransportError("connection interrupted after accepting result")
        client = Client()
        outbox = OutcomeOutbox(self.path)
        outbox.begin(5)
        outbox.save(result)
        with self.assertRaises(SenderTransportError):
            outbox.flush(client)
        recovered = OutcomeOutbox(self.path)
        self.assertEqual(recovered.pending(), [result])
        self.assertEqual(recovered.flush(client), 1)
        self.assertEqual(received, [result, result])
        self.assertEqual(recovered.pending(), [])

    def test_crash_during_driver_becomes_unknown_without_reexecuting_driver(self):
        OutcomeOutbox(self.path).begin(44)
        received = []
        class Client:
            def finish(self, outcome):
                received.append(outcome)
        recovered = OutcomeOutbox(self.path)
        recovered.flush(Client())
        self.assertEqual(received, [{"id": 44, "status": "unknown", "error": INTERRUPTED_ERROR}])
        self.assertEqual(recovered.pending(), [])

    def test_duplicate_begin_or_conflicting_final_result_cannot_overwrite(self):
        outbox = OutcomeOutbox(self.path)
        outbox.begin(6)
        with self.assertRaises(OutcomeConflict):
            outbox.begin(6)
        result = {"id": 6, "status": "sent", "error": ""}
        outbox.save(result)
        outbox.save(result)
        with self.assertRaises(OutcomeConflict):
            outbox.save({"id": 6, "status": "failed", "error": "new failure"})
        self.assertEqual(outbox.pending(), [result])

    def test_connections_are_closed_after_every_operation(self):
        outbox = OutcomeOutbox(self.path)
        outbox.save({"id": 7, "status": "failed", "error": "preflight failed"})
        self.assertEqual(len(outbox.pending()), 1)
        moved = self.path.with_name("moved.sqlite3")
        self.path.rename(moved)
        moved.unlink()

    def test_manual_server_resolution_quarantines_old_outcome_and_unblocks_new_results(self):
        outbox = OutcomeOutbox(self.path)
        old = {"id": 8, "status": "unknown", "error": INTERRUPTED_ERROR}
        fresh = {"id": 9, "status": "sent", "error": ""}
        outbox.save(old)
        outbox.save(fresh)
        received = []

        class Client:
            def finish(self, outcome):
                received.append(dict(outcome))
                if outcome["id"] == 8:
                    raise SenderOutcomeConflict("server state was manually checked")
                return {"id": 9, "status": "sent", "last_error": ""}

        self.assertEqual(outbox.flush(Client()), 1)
        self.assertEqual([item["id"] for item in received], [8, 9])
        self.assertEqual(outbox.pending(), [])
        self.assertEqual(outbox.quarantined(), [{**old, "reason": "server state was manually checked"}])

    def test_manual_sent_failed_and_retry_conflicts_are_each_quarantined(self):
        outbox = OutcomeOutbox(self.path)
        results = [
            {"id": 21, "status": "sent", "error": ""},
            {"id": 22, "status": "failed", "error": "未发送"},
            {"id": 23, "status": "unknown", "error": INTERRUPTED_ERROR},
        ]
        for result in results:
            outbox.save(result)

        class Client:
            def finish(self, _outcome):
                raise SenderOutcomeConflict("server state changed after manual review")

        self.assertEqual(outbox.flush(Client()), 0)
        self.assertEqual(outbox.pending(), [])
        self.assertEqual([item["id"] for item in outbox.quarantined()], [21, 22, 23])


class AgentInstanceLockTests(unittest.TestCase):
    def test_second_process_lock_is_rejected_and_release_allows_next_owner(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sender.lock"
            script = (
                "from film_share.sender_transport import AgentInstanceLock; "
                "import sys,time; "
                "lock=AgentInstanceLock(sys.argv[1]); lock.__enter__(); "
                "print('ready', flush=True); time.sleep(2); lock.__exit__(None,None,None)"
            )
            child = subprocess.Popen([sys.executable, "-c", script, str(path)],
                                     cwd=str(Path(__file__).parents[1]),
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     text=True, env=os.environ.copy())
            try:
                self.assertEqual(child.stdout.readline().strip(), "ready")
                with self.assertRaises(SenderInstanceBusy):
                    with AgentInstanceLock(path):
                        pass
            finally:
                child.wait(timeout=5)
            stderr = child.stderr.read()
            child.stdout.close()
            child.stderr.close()
            self.assertEqual(child.returncode, 0, stderr)
            with AgentInstanceLock(path):
                pass


if __name__ == "__main__":
    unittest.main()
