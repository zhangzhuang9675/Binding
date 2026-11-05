import json
from http.client import IncompleteRead
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from film_share.cas_client import CasClient, CasError, UnknownOutcome


class CasClientTests(unittest.TestCase):
    def test_empty_run_is_rejected_before_transport(self):
        def forbidden(*_):
            self.fail("空任务列表不能触发远程全部任务")
        with self.assertRaises(ValueError):
            CasClient("http://localhost:5005", "test-only", forbidden).run_tasks([])

    def test_add_task_checks_required_fields(self):
        def forbidden(*_):
            self.fail("无效任务不能发往远程")
        client = CasClient("http://localhost:5005", "test-only", forbidden)
        with self.assertRaises(ValueError):
            client.add_task({"taskname": "example"})

    def test_post_timeout_is_unknown_and_never_retried(self):
        calls = []
        def timeout(*args):
            calls.append(args)
            raise TimeoutError("must-not-leak-token")
        client = CasClient("http://localhost:5005", "must-not-leak-token", timeout)
        with self.assertRaises(UnknownOutcome) as caught:
            client.add_task({"taskname": "example", "shareurl": "https://pan.quark.cn/s/example", "savepath": "/影视"})
        self.assertEqual(len(calls), 1)
        self.assertNotIn("must-not-leak-token", str(caught.exception))

    def test_rejected_request_is_not_success(self):
        for status, body in ((401, b'{}'), (200, b'{"success": false, "message": "private-data"}')):
            with self.subTest(status=status):
                client = CasClient("http://localhost:5005", "test-only", lambda *_: (status, body))
                with self.assertRaises(CasError) as caught:
                    client.read_data()
                self.assertNotIn("private-data", str(caught.exception))

    def test_post_malformed_or_server_error_is_unknown(self):
        for status, body in ((500, b'error'), (200, b'<html>login</html>')):
            client = CasClient("http://localhost:5005", "test-only", lambda *_: (status, body))
            with self.assertRaises(UnknownOutcome):
                client.add_task({"taskname": "example", "shareurl": "link", "savepath": "/影视"})

    def test_real_http_auth_and_directory_query(self):
        received = []
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                parsed = urlsplit(self.path)
                received.append((parsed.path, parse_qs(parsed.query)))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                body = {"success": True, "data": {"accounts": [], "tasklist": [], "api_token": "local-test-token", "multi_drive_support": True, "task_plugins_config_default": {}}} if parsed.path == "/data" else {"success": True, "data": {"list": []}}
                self.wfile.write(json.dumps(body).encode())

            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            client = CasClient(f"http://127.0.0.1:{server.server_port}", "local-test-token")
            self.assertEqual(client.read_data()["tasklist"], [])
            self.assertEqual(client.list_directory("夸克一", "/影视 目录")["success"], True)
            self.assertEqual(received, [
                ("/data", {"token": ["local-test-token"]}),
                ("/get_savepath_detail", {"account_name": ["夸克一"], "path": ["/影视 目录"], "token": ["local-test-token"]}),
            ])
        finally:
            server.shutdown()
            server.server_close()
            worker.join()

    def test_run_output_is_returned_not_parsed_as_transfer_success(self):
        client = CasClient("http://localhost:5005", "test-only", lambda *_: (200, "任务正在执行".encode()))
        self.assertEqual(client.run_tasks([{"taskname": "example"}]), "任务正在执行")

    def test_run_login_rejection_is_not_execution_output(self):
        client = CasClient("http://localhost:5005", "test-only", lambda *_: (200, b'{"success":false,"message":"not logged in"}'))
        with self.assertRaises(CasError):
            client.run_tasks([{"taskname": "example"}])

    def test_truncated_write_response_is_unknown(self):
        def truncated(*_):
            raise IncompleteRead(b"private-response", 100)
        client = CasClient("http://localhost:5005", "test-only", truncated)
        with self.assertRaises(UnknownOutcome) as caught:
            client.add_task({"taskname": "example", "shareurl": "link", "savepath": "/影视"})
        self.assertNotIn("private-response", str(caught.exception))

    def test_malformed_config_envelope_is_rejected(self):
        for data in (None, {"accounts": [], "tasklist": "wrong"}, {"accounts": ["wrong"], "tasklist": []}):
            body = json.dumps({"success": True, "data": data}).encode()
            client = CasClient("http://localhost:5005", "test-only", lambda *_: (200, body))
            with self.subTest(data=data), self.assertRaises(CasError):
                client.read_data()


if __name__ == "__main__":
    unittest.main()
