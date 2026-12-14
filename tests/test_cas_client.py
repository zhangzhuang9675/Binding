import ast
import io
import json
from http.client import IncompleteRead
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from film_share.cas_client import CasClient, CasError, UnknownOutcome


class CasClientTests(unittest.TestCase):
    def test_vendor_reload_restores_binding_scan_scope_after_relational_export(self):
        source = Path(__file__).resolve().parents[1] / "vendor/cloud-auto-save/app/run.py"
        tree = ast.parse(source.read_text(encoding="utf-8"))
        names = {"_normalize_cookie_list", "_sanitize_config_data", "_load_config_from_db"}
        nodes = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
        raw = {
            "accounts": [{
                "name": "百度",
                "drive_type": "baidu",
                "sync_root_fid": "folder-1",
                "sync_root_path": "/指定目录",
            }],
            "tasklist": [],
        }

        class SyncDB:
            def get_app_config(self, _key):
                return json.dumps(raw, ensure_ascii=False)

            def export_config_dict(self, username="admin"):
                return {
                    "accounts": [{"name": "百度", "drive_type": "baidu", "cookie": "PRIVATE"}],
                    "tasklist": [],
                }

        environment = {
            "json": json,
            "os": os,
            "sync_db": SyncDB(),
            "CONFIG_DB_KEY": "quark_config",
        }
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), "exec"), environment)
        restored = environment["_load_config_from_db"]()

        account = restored["accounts"][0]
        self.assertEqual(account["sync_root_fid"], "folder-1")
        self.assertEqual(account["sync_root_path"], "/指定目录")

    def test_operations_reads_only_bridge_endpoint_and_rejects_malformed(self):
        calls = []
        def transport(method, path, body):
            calls.append((method, path, body))
            return 200, b'{"success":true,"data":{"scheduler":{"status":"paused"}}}'
        client = CasClient('http://fixture', 'test-secret', transport)
        self.assertEqual(client.operations_state()['scheduler']['status'], 'paused')
        self.assertEqual(calls, [('GET', '/api/binding/admin/operations', None)])
        for raw in (b'{"success":true}', b'{"success":true,"data":[]}'):
            with self.subTest(response=raw):
                client = CasClient('http://fixture', 'test-secret', lambda *_: (200, raw))
                with self.assertRaises(CasError):
                    client.operations_state()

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
            client = CasClient(f"http://127.0.0.1:{server.server_port}", "local-test-token", auth_mode="query")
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

    def auth_server(self, *, bearer_capable=True, reject_writes=False):
        received = []
        class Handler(BaseHTTPRequestHandler):
            def handle_request(self):
                parsed = urlsplit(self.path)
                query = parse_qs(parsed.query)
                authorization = self.headers.get("Authorization")
                received.append((self.command, parsed.path, query, authorization))
                if self.command == "POST":
                    self.rfile.read(int(self.headers.get("Content-Length", 0)))
                status, body = 200, {"success": True}
                if parsed.path == "/api/binding/capabilities":
                    if bearer_capable and authorization == "Bearer fixture-private-token":
                        body["data"] = {"version": 1, "bearer_auth": True, "full_baidu_pagination": True}
                    else:
                        status, body = 401, {"success": False}
                elif reject_writes and self.command == "POST":
                    status, body = 401, {"success": False}
                elif parsed.path == "/data":
                    body["data"] = {"accounts": [], "tasklist": []}
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(body).encode())

            do_GET = handle_request
            do_POST = handle_request

            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}", received

    def test_auto_negotiation_keeps_bundled_credentials_out_of_every_url(self):
        base, received = self.auth_server()
        client = CasClient(base, "fixture-private-token")
        self.assertEqual(client.read_data()["accounts"], [])
        self.assertTrue(client.add_task({"taskname": "example", "shareurl": "link", "savepath": "/films"})["success"])
        self.assertEqual(received, [
            ("GET", "/api/binding/capabilities", {}, "Bearer fixture-private-token"),
            ("GET", "/data", {}, "Bearer fixture-private-token"),
            ("POST", "/api/add_task", {}, "Bearer fixture-private-token"),
        ])

    def test_auto_negotiation_selects_legacy_query_before_any_write(self):
        base, received = self.auth_server(bearer_capable=False)
        client = CasClient(base, "fixture-private-token")
        self.assertTrue(client.add_task({"taskname": "example", "shareurl": "link", "savepath": "/films"})["success"])
        self.assertEqual(received, [
            ("GET", "/api/binding/capabilities", {}, "Bearer fixture-private-token"),
            ("POST", "/api/add_task", {"token": ["fixture-private-token"]}, None),
        ])

    def test_rejected_bearer_write_is_never_replayed_with_query_auth(self):
        for mode in ("auto", "bearer"):
            with self.subTest(mode=mode):
                base, received = self.auth_server(reject_writes=True)
                client = CasClient(base, "fixture-private-token", auth_mode=mode)
                with self.assertRaises(CasError) as caught:
                    client.add_task({"taskname": "example", "shareurl": "link", "savepath": "/films"})
                self.assertEqual(caught.exception.status, 401)
                writes = [request for request in received if request[0] == "POST"]
                self.assertEqual(writes, [("POST", "/api/add_task", {}, "Bearer fixture-private-token")])
                self.assertEqual(len(received), 2 if mode == "auto" else 1)

    def pinned_run_stream(self):
        """Execute the vendored route with a fictional process, not its app.

        This exercises the real v0.8.18 output/DONE framing without importing
        upstream dependencies, starting an engine, or running a transfer.
        """
        source = Path(__file__).resolve().parents[1] / "vendor/cloud-auto-save/app/run.py"
        tree = ast.parse(source.read_text(encoding="utf-8"))
        route = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "run_script_now")
        route.decorator_list = []
        process = types.SimpleNamespace(stdout=io.StringIO("没有可保存文件\n"), wait=lambda timeout: 0)
        environment = {
            "is_login": lambda: True,
            "request": types.SimpleNamespace(json={"tasklist": [{"taskname": "fictional"}]}),
            "logging": types.SimpleNamespace(info=lambda *_: None),
            "time": time, "os": os, "json": json,
            "_export_config_to_tempfile": lambda: None,
            "PYTHON_PATH": sys.executable, "SCRIPT_PATH": "fictional.py", "CONFIG_PATH": "fictional.json",
            "subprocess": types.SimpleNamespace(Popen=lambda *args, **kwargs: process, PIPE=-1, STDOUT=-2),
            "_run_procs_lock": threading.Lock(), "_run_procs": {},
            "_handle_linked_sync_tasks": lambda *_: None,
            "Response": lambda frames, **kwargs: frames,
            "stream_with_context": lambda frames: frames,
        }
        exec(compile(ast.Module(body=[route], type_ignores=[]), str(source), "exec"), environment)
        return "".join(environment["run_script_now"]()).encode("utf-8")

    def test_local_http_accepts_pinned_engine_sse_ack_without_claiming_transfer_success(self):
        raw = self.pinned_run_stream()
        writes = []
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                writes.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream;charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        client = CasClient(f"http://127.0.0.1:{server.server_port}", "fictional-token", auth_mode="bearer")
        output = client.run_tasks([{"taskname": "fictional"}])
        self.assertEqual(output, "data: 没有可保存文件\n\n\ndata: [DONE]\n\n")
        self.assertEqual(writes, [("/run_script_now", {"tasklist": [{"taskname": "fictional"}]})])

    def test_inconclusive_run_bodies_are_unknown_and_never_retried(self):
        bodies = (b"", b"<html>login</html>", "任务正在执行".encode(), b'{"success":true}',
                  b"data: still running\n\n", b"data: [DONE]", b"data: [DONE]\n",
                  b"data: output\n\ndata: [DONE]\n\ntrailing garbage",
                  b"garbage\n\ndata: [DONE]\n\n", b"data: [DONE]\n\ndata: late output\n\n",
                  b"data: \xff\n\ndata: [DONE]\n\n")
        for raw in bodies:
            with self.subTest(raw=raw):
                calls = []
                def transport(*args):
                    calls.append(args)
                    return 200, raw
                client = CasClient("http://localhost:5005", "fictional-token", transport)
                with self.assertRaises(UnknownOutcome) as caught:
                    client.run_tasks([{"taskname": "fictional"}])
                self.assertEqual(len(calls), 1)
                self.assertNotIn("fictional-token", str(caught.exception))

    def test_complete_terminal_sse_event_allows_no_output_and_crlf(self):
        for raw in (b"data: [DONE]\n\n", b"data: fictional output\r\n\r\ndata: [DONE]\r\n\r\n"):
            with self.subTest(raw=raw):
                client = CasClient("http://localhost:5005", "fictional-token", lambda *_: (200, raw))
                self.assertEqual(client.run_tasks([{"taskname": "fictional"}]), raw.decode("utf-8"))

    def test_terminal_sse_with_explicit_source_failure_is_a_failed_submission(self):
        raw = "data: 来源链接已失效，跳过本轮\n\ndata: [DONE]\n\n".encode()
        client = CasClient("http://localhost:5005", "fictional-token", lambda *_: (200, raw))
        with self.assertRaisesRegex(CasError, "来源链接已失效"):
            client.run_tasks([{"taskname": "fictional"}])

    def test_incomplete_run_ack_is_durable_across_reopen_and_not_submitted_again(self):
        from film_share.models import Drive, TransferRequest, Work
        from film_share.store import Store
        from film_share.workflow import execute_resource_transfer

        writes = []
        def transport(method, path, body):
            if method == "GET" and path == "/data":
                return 200, b'{"success":true,"data":{"accounts":[{"name":"q","drive_type":"quark","enabled":true}],"tasklist":[]}}'
            writes.append((method, path, body))
            return 200, b"data: fictional output without completion\n\n"
        request = TransferRequest("fictional-work", Drive.QUARK, "q", "https://pan.quark.cn/s/fictional", "/fictional")
        client = CasClient("http://localhost:5005", "fictional-token", transport)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.sqlite3"
            with Store(path) as store:
                store.upsert_work(Work("fictional-work", "fictional", None, None))
                result = execute_resource_transfer(store, client, request, "once", service="fictional")
            self.assertEqual(result["status"], "unknown")
            self.assertFalse(result["completion_verified"])
            with Store(path) as reopened:
                again = execute_resource_transfer(reopened, client, request, "once", service="fictional")
            self.assertEqual(again["status"], "unknown")
        self.assertEqual([(method, path) for method, path, _ in writes], [("POST", "/run_script_now")])

    def test_run_login_rejection_is_not_execution_output(self):
        client = CasClient("http://localhost:5005", "test-only", lambda *_: (200, b'{"success":false,"message":"not logged in"}'))
        with self.assertRaises(CasError) as caught:
            client.run_tasks([{"taskname": "example"}])
        self.assertIs(type(caught.exception), CasError)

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
