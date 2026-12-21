import http.client
import json
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from film_share.web_server import create_server


class WebServerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        with patch.dict("os.environ", {"BINDING_SENDER_AUTOSTART": "0"}):
            self.server = create_server("127.0.0.1", 0, self.temp.name)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_port
        self.cookie = ""
        self.csrf = ""

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()

    def request(self, path, data=None, **overrides):
        connection = http.client.HTTPConnection("127.0.0.1", self.port)
        headers = {"Origin": f"http://127.0.0.1:{self.port}", "Content-Type": "application/json", "Cookie": self.cookie, "X-CSRF-Token": self.csrf, **overrides}
        connection.request("POST" if data is not None else "GET", path, json.dumps(data) if data is not None else None, headers)
        response = connection.getresponse()
        cookie = response.getheader("Set-Cookie")
        if cookie:
            self.cookie = cookie.split(";")[0]
        result = json.loads(response.read())
        connection.close()
        return response.status, result

    def setup_admin(self):
        code, session = self.request("/api/setup", {"password": "test-password-only"})
        self.assertEqual(code, 200)
        self.csrf = session["csrf"]

    def test_first_setup_login_logout_and_password_not_in_state(self):
        self.assertEqual(self.request("/api/state")[0], 401)
        self.assertTrue(self.request("/api/session")[1]["needs_setup"])
        self.setup_admin()
        self.assertEqual(self.request("/api/setup", {"password": "another-password"})[0], 409)
        code, state = self.request("/api/state")
        self.assertEqual(code, 200)
        self.assertNotIn("test-password-only", str(state))
        self.assertEqual(self.request("/api/logout", {})[0], 200)
        self.assertEqual(self.request("/api/state")[0], 401)
        self.assertEqual(self.request("/api/login", {"password": "wrong-password"})[0], 401)
        code, session = self.request("/api/login", {"password": "test-password-only"})
        self.assertEqual(code, 200)
        self.assertTrue(session["authenticated"])

    def test_authenticated_session_survives_web_server_restart(self):
        self.setup_admin()
        cookie, csrf = self.cookie, self.csrf
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

        self.server = create_server("127.0.0.1", 0, self.temp.name)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_port
        self.cookie, self.csrf = cookie, csrf

        code, session = self.request("/api/session")
        self.assertEqual(code, 200)
        self.assertTrue(session["authenticated"])
        self.assertEqual(self.request("/api/state")[0], 200)

    def test_numeric_loopback_page_navigation_uses_localhost_alias(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.port)
        connection.request("GET", "/", headers={"Host": f"127.0.0.1:{self.port}"})
        response = connection.getresponse()
        self.assertEqual(response.status, 307)
        self.assertEqual(response.getheader("Location"), f"http://localhost:{self.port}/")
        response.read()
        connection.close()

        self.setup_admin()
        code, session = self.request(
            "/api/session",
            Host=f"localhost:{self.port}",
            Origin=f"http://localhost:{self.port}",
        )
        self.assertEqual(code, 200)
        self.assertTrue(session["authenticated"])

    def test_csrf_origin_and_host_are_checked(self):
        self.setup_admin()
        self.assertEqual(self.request("/api/settings", {}, **{"X-CSRF-Token": "wrong"})[0], 403)
        self.assertEqual(self.request("/api/settings", {}, Origin="http://evil.example")[0], 403)
        self.assertEqual(self.request("/api/state", Host="evil.example")[0], 403)

    def test_read_queries_reject_unknown_and_duplicate_parameters(self):
        self.setup_admin()
        for path in (
            "/api/session?unexpected=1",
            "/api/state?unexpected=1",
            "/api/inventory?search=example&search=duplicate",
            "/api/inventory/tree?unexpected=1",
            "/api/resources?page=1&page=2",
            "/api/delivery?status=pending&status=failed",
            "/api/transfer-runs?limit=10&limit=20",
        ):
            with self.subTest(path=path):
                self.assertEqual(self.request(path)[0], 400)

    def test_agent_authentication_precedes_json_parsing(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.port)
        connection.request(
            "POST", "/api/agent/heartbeat", "not-json",
            {"Origin": f"http://127.0.0.1:{self.port}", "Content-Type": "application/json"},
        )
        response = connection.getresponse()
        self.assertEqual(response.status, 401)
        self.assertTrue(json.loads(response.read()).get("error"))
        connection.close()

    def test_rejected_posts_deliver_json_without_aborting_the_connection(self):
        # http.client sends headers and body separately. Closing an early
        # rejection with unread body bytes can reset the connection on Windows.
        for attempt in range(100):
            with self.subTest(attempt=attempt):
                connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=3)
                try:
                    connection.request('POST', '/api/settings', '{}', {
                        'Origin': 'http://evil.example', 'Content-Type': 'application/json'})
                    response = connection.getresponse()
                    self.assertEqual(response.status, 403)
                    self.assertTrue(json.loads(response.read()).get('error'))
                finally:
                    connection.close()

    def test_early_rejection_does_not_wait_for_an_incomplete_request_body(self):
        with socket.create_connection(('127.0.0.1', self.port), timeout=2) as connection:
            connection.sendall((
                f'POST /api/settings HTTP/1.0\r\nHost: 127.0.0.1:{self.port}\r\n'
                'Origin: http://evil.example\r\nContent-Length: 1024\r\n\r\n').encode())
            started = time.monotonic()
            response = http.client.HTTPResponse(connection)
            response.begin()
            self.assertEqual(response.status, 403)
            self.assertTrue(json.loads(response.read()).get('error'))
            # The handler must finish its bounded drain even though this client
            # leaves all advertised bytes unsent and keeps the socket open.
            self.assertEqual(connection.recv(1), b'')
            self.assertLess(time.monotonic() - started, 1.5)

    def test_http_settings_save_and_bad_input_are_sanitized(self):
        self.setup_admin()
        self.assertEqual(self.request("/api/settings", {"cas_token": "private-token-value"})[0], 200)
        code, state = self.request("/api/state")
        self.assertEqual(code, 200)
        self.assertNotIn("private-token-value", str(state))
        self.assertEqual(self.request("/api/groups", [1, 2])[0], 400)
        self.assertEqual(self.request("/api/groups", {"channel": "note"})[0], 400)
        self.assertEqual(self.request("/api/unknown", {})[0], 404)

    def test_remote_retry_failed_route_is_exposed(self):
        self.setup_admin()
        expected = {"queued": 3}
        with patch.object(self.server.app, "remote_action", return_value=expected) as action:
            code, result = self.request("/api/remote/retry-failed", {})
        self.assertEqual((code, result), (200, expected))
        action.assert_called_once_with("retry-failed", {})

    def test_transfer_run_routes_return_redacted_summary_and_events(self):
        self.setup_admin()
        run = self.server.app.transfer_runs.start(
            service='svc', work_key='work:run', drive='quark', account='account-a',
            account_fingerprint='private-fingerprint', source_url='https://pan.quark.cn/s/a',
            save_path='/影视/作品', mode='once', action='run_once')
        self.server.app.transfer_runs.event(run['id'], 'dispatch', 'token=private-token', {'token': 'secret'})
        code, rows = self.request('/api/transfer-runs?work_key=work:run')
        self.assertEqual(code, 200)
        self.assertEqual(rows['items'][0]['id'], run['id'])
        self.assertNotIn('private-fingerprint', json.dumps(rows, ensure_ascii=False))
        code, detail = self.request('/api/transfer-runs/' + str(run['id']))
        self.assertEqual(code, 200)
        self.assertNotIn('private-token', json.dumps(detail, ensure_ascii=False))
        self.assertEqual(detail['events'][-1]['data'], {})

    def test_static_traversal_is_not_served(self):
        self.assertEqual(self.request("/../web.sqlite3")[0], 404)
        self.assertEqual(self.request("/api/../web.sqlite3")[0], 404)

    def test_notification_query_passes_exact_work_and_rejects_ambiguous_scope(self):
        self.setup_admin()
        work_key = 'work:' + 'd' * 24
        expected = {'works': [], 'subscriptions': [], 'batches': []}
        with patch.object(self.server.app, 'update_notification_state', return_value=expected) as reader:
            self.assertEqual(self.request('/api/update-notifications?work_key=' + work_key), (200, expected))
            reader.assert_called_once_with(work_key=work_key)
            reader.reset_mock()
            for query in ('work_key=', 'work_key=invalid', 'work_key=' + work_key + '&work_key=' + work_key, 'other=1'):
                with self.subTest(query=query):
                    self.assertEqual(self.request('/api/update-notifications?' + query)[0], 400)
            reader.assert_not_called()

    def test_followup_query_passes_exact_work_and_rejects_ambiguous_scope(self):
        self.setup_admin()
        work_key = 'work:' + 'e' * 24
        expected = {'active': [], 'completed': [], 'events': []}
        with patch.object(self.server.app.followups, 'state', return_value=expected) as reader:
            self.assertEqual(self.request('/api/followups?work_key=' + work_key), (200, expected))
            reader.assert_called_once_with(work_key=work_key)
            reader.reset_mock()
            for query in ('work_key=', 'work_key=invalid', 'work_key=' + work_key + '&work_key=' + work_key, 'other=1'):
                with self.subTest(query=query):
                    self.assertEqual(self.request('/api/followups?' + query)[0], 400)
            reader.assert_not_called()

    def test_delivery_queue_is_per_target_and_tracks_result(self):
        self.setup_admin()
        code, group = self.request("/api/groups", {"channel": "qq", "identifier": "100", "name": "QQ群", "enabled": True})
        self.assertEqual(code, 200)
        code, xhs_group = self.request("/api/groups", {"channel": "xiaohongshu", "name": "小红书群", "enabled": True})
        self.assertEqual(code, 200)
        self.assertNotIn("identifier", xhs_group)
        state = self.request("/api/state")[1]
        public_xhs = next(item for item in state["groups"] if item["id"] == xhs_group["id"])
        self.assertNotIn("identifier", public_xhs)
        code, jobs = self.request("/api/delivery/enqueue", {"message": {"title": "示例剧", "text": "更新到 1 集"}})
        self.assertEqual(code, 200)
        self.assertEqual(len(jobs), 2)
        qq_job = next(job for job in jobs if job["target_identifier"] == "100")
        self.assertEqual(self.request("/api/delivery")[1][0]["status"], "pending")
        code, page = self.request(f"/api/delivery?id={qq_job['id']}")
        self.assertEqual(code, 200)
        self.assertEqual([job['id'] for job in page['items']], [qq_job['id']])
        self.assertEqual(page['counts'], {'pending': 1})
        self.assertEqual(self.request('/api/delivery?id=0')[0], 400)
        self.assertEqual(self.request('/api/delivery?channel=qq&status=sent')[1]['counts'], {'pending': 1})
        code, job = self.request("/api/delivery/claim", {"id": qq_job["id"]})
        self.assertEqual((code, job["status"]), (200, "sending"))
        code, job = self.request("/api/delivery/finish", {"id": jobs[0]["id"], "status": "sent"})
        self.assertEqual((code, job["status"]), (200, "sent"))

    def test_delivery_recovery_requires_explicit_retry_or_reconciliation(self):
        self.setup_admin()
        self.request("/api/groups", {"channel": "qq", "identifier": "100", "name": "QQ群", "enabled": True})
        jobs = self.request("/api/delivery/enqueue", {"message": {"title": "恢复", "text": "正文"}})[1]
        job_id = jobs[0]["id"]
        self.assertEqual(self.request("/api/delivery/claim", {"id": job_id})[0], 200)
        self.assertEqual(self.request("/api/delivery/finish", {"id": job_id, "status": "failed", "error": "窗口未找到"})[0], 200)
        code, retried = self.request("/api/delivery/retry", {"id": job_id})
        self.assertEqual((code, retried["status"], retried["last_error"]), (200, "pending", ""))
        self.assertEqual(self.request("/api/delivery/claim", {"id": job_id})[0], 200)
        self.server.app.deliveries.recover_orphans()
        code, reconciled = self.request("/api/delivery/reconcile", {"id": job_id, "status": "sent"})
        self.assertEqual((code, reconciled["status"]), (200, "sent"))
        code, rejected = self.request("/api/delivery/retry", {"id": job_id})
        self.assertEqual(code, 400)
        self.assertIn("发送失败", rejected["error"])

    def test_agent_targeted_claim_is_exact_and_requires_pairing(self):
        self.setup_admin()
        code, group = self.request("/api/groups", {"channel": "qq", "identifier": "123", "name": "123", "enabled": True})
        self.assertEqual(code, 200)
        code, jobs = self.request("/api/delivery/enqueue", {"message": {"title": "定向任务", "text": "正文"}})
        self.assertEqual(code, 200)
        code, paired = self.request("/api/agent/token", {})
        self.assertEqual(code, 200)
        token = paired["token"]
        code, claimed = self.request(f"/api/agent/next?job_id={jobs[0]['id']}", Authorization=f"Bearer {token}")
        self.assertEqual((code, claimed["job"]["id"], claimed["job"]["status"]), (200, jobs[0]["id"], "sending"))
        code, rejected = self.request(f"/api/agent/next?job_id={jobs[0]['id']}", Authorization=f"Bearer {token}")
        self.assertEqual(code, 400)
        self.assertIn("不能发送", rejected["error"])
        code, finished = self.request("/api/agent/finish", {"id": jobs[0]["id"], "status": "sent"}, Authorization=f"Bearer {token}")
        self.assertEqual((code, finished["status"]), (200, "sent"))

    def test_agent_start_endpoint_launches_local_supervisor(self):
        self.setup_admin()
        token = self.server.app.pair_sender_agent()["token"]
        config_path = self.server.app.data_dir / "sender" / "sender.json"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(json.dumps({"base_url": f"http://127.0.0.1:{self.port}", "token": token}), encoding="utf-8")
        with patch.object(self.server.app.project_sender, "windows", True), patch("film_share.project_sender.ProcessJob.popen") as launch:
            code, result = self.request("/api/agent/start", {})
        self.assertEqual(code, 200)
        self.assertEqual((result["started"], result["already_running"]), (True, False))
        self.assertEqual(launch.call_count, 1)
        self.assertNotIn(token, json.dumps(result))

    def test_agent_cannot_claim_failed_job_without_explicit_retry(self):
        self.setup_admin()
        self.request("/api/groups", {"channel": "qq", "identifier": "123", "name": "123", "enabled": True})
        jobs = self.request("/api/delivery/enqueue", {"message": {"title": "失败任务", "text": "正文"}})[1]
        token = self.request("/api/agent/token", {})[1]["token"]
        job_id = jobs[0]["id"]
        code, claimed = self.request(f"/api/agent/next?job_id={job_id}", Authorization=f"Bearer {token}")
        self.assertEqual((code, claimed["job"]["status"]), (200, "sending"))
        self.assertEqual(self.request("/api/agent/finish", {"id": job_id, "status": "failed", "error": "窗口未找到"}, Authorization=f"Bearer {token}")[0], 200)
        code, rejected = self.request(f"/api/agent/next?job_id={job_id}", Authorization=f"Bearer {token}")
        self.assertEqual(code, 400)
        self.assertIn("显式重试", rejected["error"])
        self.assertEqual(self.server.app.deliveries.get(job_id)["status"], "failed")
        self.assertEqual(self.server.app.deliveries.get(job_id)["attempts"], 1)
        self.assertEqual(self.request("/api/delivery/retry", {"id": job_id})[0], 200)
        code, retried = self.request(f"/api/agent/next?job_id={job_id}", Authorization=f"Bearer {token}")
        self.assertEqual((code, retried["job"]["status"]), (200, "sending"))

    def test_agent_blank_or_ambiguous_target_id_never_claims_another_job(self):
        self.setup_admin()
        self.request("/api/groups", {"channel": "qq", "identifier": "123", "name": "123", "enabled": True})
        code, jobs = self.request("/api/delivery/enqueue", {"message": {"title": "定向任务", "text": "正文"}})
        self.assertEqual(code, 200)
        token = self.request("/api/agent/token", {})[1]["token"]
        for suffix in ("job_id=", "job_id=0", "job_id=bad", f"job_id=&job_id={jobs[0]['id']}"):
            with self.subTest(query=suffix):
                self.assertEqual(self.request("/api/agent/next?" + suffix, Authorization=f"Bearer {token}")[0], 400)
                self.assertEqual(self.server.app.deliveries.get(jobs[0]["id"])["status"], "pending")
        self.assertEqual(self.request(f"/api/agent/next?job_id={jobs[0]['id']}")[0], 401)
        self.assertEqual(self.server.app.deliveries.get(jobs[0]["id"])["status"], "pending")

    def test_agent_orphan_recovery_requires_bearer_and_never_requeues(self):
        self.setup_admin()
        self.request("/api/groups", {"channel": "qq", "identifier": "123", "name": "123", "enabled": True})
        code, jobs = self.request("/api/delivery/enqueue", {"message": {"title": "中断任务", "text": "正文"}})
        self.assertEqual(code, 200)
        token = self.request("/api/agent/token", {})[1]["token"]
        self.server.app.deliveries.claim(jobs[0]["id"])
        self.assertEqual(self.request("/api/agent/recover", {})[0], 401)
        self.assertEqual(self.request("/api/agent/recover", {}, Authorization="Bearer wrong")[0], 401)
        self.assertEqual(self.server.app.deliveries.get(jobs[0]["id"])["status"], "sending")
        self.assertEqual(self.request("/api/agent/recover", {"id": jobs[0]["id"]}, Authorization=f"Bearer {token}")[0], 400)
        code, result = self.request("/api/agent/recover", {}, Authorization=f"Bearer {token}", Origin="", Cookie="", **{"X-CSRF-Token": ""})
        self.assertEqual((code, result), (200, {"recovered": [jobs[0]["id"]]}))
        job = self.server.app.deliveries.get(jobs[0]["id"])
        self.assertEqual((job["status"], job["attempts"]), ("unknown", 1))
        self.assertIn("不会自动重发", job["last_error"])
        self.assertEqual(self.request("/api/agent/next", Authorization=f"Bearer {token}")[1], {"job": None})
        self.assertEqual(self.request("/api/agent/recover", {}, Authorization=f"Bearer {token}")[1], {"recovered": []})

    def test_password_change_requires_current_password_and_invalidates_session(self):
        self.setup_admin()
        code, state = self.request("/api/state")
        self.assertEqual(code, 200)
        self.assertEqual(state["account"]["username"], "admin")
        self.assertEqual(self.request("/api/password", {"current_password": "wrong-password", "new_password": "new-password", "confirm_password": "new-password"})[0], 400)
        code, result = self.request("/api/password", {"current_password": "test-password-only", "new_password": "new-password", "confirm_password": "new-password"})
        self.assertEqual(code, 200)
        self.assertTrue(result["changed"])
        self.assertEqual(self.request("/api/state")[0], 401)
        code, session = self.request("/api/login", {"password": "new-password"})
        self.assertEqual(code, 200)
        self.csrf = session["csrf"]
        self.assertEqual(self.request("/api/resource-sources", {"sources": [{"id": "source", "name": "自定义来源", "url": "https://example.com/", "enabled": True}]})[0], 200)
        self.assertEqual(self.request("/api/state")[1]["settings"]["resource_sources"][0]["name"], "自定义来源")

    def test_local_password_recovery_revokes_existing_http_session(self):
        from film_share.admin_recovery import reset_admin_password
        self.setup_admin()
        reset_admin_password(self.temp.name, 'recovered-password', 'recovered-password')
        self.assertEqual(self.request('/api/state')[0], 401)
        self.assertEqual(self.request('/api/login', {'password': 'test-password-only'})[0], 401)
        self.assertEqual(self.request('/api/login', {'password': 'recovered-password'})[0], 200)

    def test_reset_during_login_cannot_give_old_password_a_new_revision_session(self):
        from film_share.admin_recovery import reset_admin_password
        from film_share.web_server import password_hash
        self.setup_admin()
        self.request('/api/logout', {})
        verified, resume = threading.Event(), threading.Event()
        replies, errors = [], []

        def hash_then_pause(password, salt=None):
            result = password_hash(password, salt)
            if password == 'test-password-only' and salt is not None:
                verified.set()
                if not resume.wait(5):
                    raise RuntimeError('test login boundary timed out')
            return result

        def login():
            try:
                replies.append(self.request('/api/login', {'password': 'test-password-only'}))
            except Exception as error:
                errors.append(error)

        with patch('film_share.web_server.password_hash', side_effect=hash_then_pause):
            request = threading.Thread(target=login)
            request.start()
            try:
                self.assertTrue(verified.wait(5))
                reset_admin_password(self.temp.name, 'recovered-password', 'recovered-password')
            finally:
                resume.set()
                request.join(timeout=5)
        self.assertFalse(request.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(replies[0][0], 401)
        self.assertEqual(self.request('/api/state')[0], 401)
        self.assertEqual(self.request('/api/login', {'password': 'recovered-password'})[0], 200)

    def test_reset_during_web_password_verification_is_not_overwritten(self):
        from film_share.admin_recovery import reset_admin_password
        from film_share.web_server import password_hash
        from film_share.web_store import WebStore
        self.setup_admin()
        verified, resume = threading.Event(), threading.Event()
        replies, errors = [], []

        def hash_then_pause(password, salt=None):
            result = password_hash(password, salt)
            if password == 'test-password-only' and salt is not None:
                verified.set()
                if not resume.wait(5):
                    raise RuntimeError('test change boundary timed out')
            return result

        def change():
            try:
                replies.append(self.request('/api/password', {'current_password': 'test-password-only',
                    'new_password': 'web-new-password', 'confirm_password': 'web-new-password'}))
            except Exception as error:
                errors.append(error)

        with patch('film_share.web_server.password_hash', side_effect=hash_then_pause):
            request = threading.Thread(target=change)
            request.start()
            try:
                self.assertTrue(verified.wait(5))
                reset_admin_password(self.temp.name, 'recovered-password', 'recovered-password')
            finally:
                resume.set()
                request.join(timeout=5)
        self.assertFalse(request.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(replies[0][0], 400)
        self.assertEqual(self.request('/api/login', {'password': 'web-new-password'})[0], 401)
        self.assertEqual(self.request('/api/login', {'password': 'recovered-password'})[0], 200)
        with WebStore(self.server.app.web_path) as store:
            details = [row[0] for row in store.db.execute("SELECT detail FROM activity WHERE action='auth'")]
        self.assertNotIn('已修改管理密码', details)

    def test_session_also_expires_when_verified_password_hash_changes(self):
        from film_share.web_server import password_hash
        from film_share.web_store import WebStore
        self.setup_admin()
        with WebStore(self.server.app.web_path) as store:
            store.update({'admin_password': password_hash('changed-without-revision')})
        self.assertEqual(self.request('/api/state')[0], 401)

    def test_web_password_change_rotates_revision_and_rolls_back_on_audit_failure(self):
        from film_share.web_store import WebStore
        self.setup_admin()
        with WebStore(self.server.app.web_path) as store:
            before = store.settings()
            with store.db:
                store.db.execute("CREATE TRIGGER reject_password_audit BEFORE INSERT ON activity WHEN NEW.detail='已修改管理密码' BEGIN SELECT RAISE(ABORT, 'fixture audit failure'); END")
        payload = {'current_password': 'test-password-only', 'new_password': 'web-new-password', 'confirm_password': 'web-new-password'}
        self.assertEqual(self.request('/api/password', payload)[0], 500)
        with WebStore(self.server.app.web_path) as store:
            self.assertEqual(store.settings(), before)
            with store.db:
                store.db.execute('DROP TRIGGER reject_password_audit')
        self.assertEqual(self.request('/api/state')[0], 200)
        self.assertEqual(self.request('/api/password', payload)[0], 200)
        with WebStore(self.server.app.web_path) as store:
            after = store.settings()
        self.assertNotEqual(after['admin_password'], before['admin_password'])
        self.assertNotEqual(after['admin_session_version'], before.get('admin_session_version', ''))

    def test_resource_submit_is_authenticated_csrf_protected_and_idempotent(self):
        from tests.test_resource_submission import EngineFixture
        from film_share.web_store import WebStore
        from tests.test_resources import candidate
        self.assertEqual(self.request('/api/resources/submit', {'id': 1})[0], 401)
        self.setup_admin()
        app = self.server.app
        with WebStore(app.web_path) as store:
            store.update({'cas_base_url': 'https://fictional-engine.example', 'cas_token': 'fixture-secret',
                          'quark_account': 'q'})
        fixture = EngineFixture()
        app.remote.discover(app.service_id(), {'accounts': fixture.accounts, 'tasklist': []})
        with WebStore(app.web_path) as store, store.db:
            store.db.execute("UPDATE remote_accounts SET status='complete',accessible=1")
        saved = app.resources.save(candidate(description='全24集'))
        self.assertEqual(self.request('/api/resources/submit', {'id': saved['id']}, **{'X-CSRF-Token': 'wrong'})[0], 403)
        with patch('film_share.web_services.CasClient', side_effect=lambda *_: fixture.client()):
            status, result = self.request('/api/resources/submit', {'id': saved['id']})
            self.assertEqual(status, 200)
            self.assertEqual(result['results'][0]['status'], 'submitted')
            self.assertFalse(result['completion_verified'])
            self.assertEqual(self.request('/api/resources/submit', {'id': saved['id']})[0], 200)
        self.assertEqual([path for path, _ in fixture.writes], ['/run_script_now'])
        self.assertNotIn('fixture-secret', str(result))

    def test_incomplete_library_scan_blocks_resource_write(self):
        from tests.test_resource_submission import EngineFixture
        from film_share.web_store import WebStore
        from tests.test_resources import candidate
        self.setup_admin()
        app = self.server.app
        with WebStore(app.web_path) as store:
            store.update({'cas_base_url': 'https://fictional-engine.example', 'cas_token': 'fixture-secret', 'quark_account': 'q'})
        fixture = EngineFixture()
        app.remote.discover(app.service_id(), {'accounts': fixture.accounts, 'tasklist': []})
        saved = app.resources.save(candidate(description='全24集'))
        with patch('film_share.web_services.CasClient', side_effect=lambda *_: fixture.client()):
            status, result = self.request('/api/resources/submit', {'id': saved['id']})
        self.assertEqual(status, 200)
        self.assertEqual(result['results'][0]['status'], 'blocked')
        self.assertIn('仓库', result['results'][0]['reason'])
        self.assertEqual(fixture.writes, [])

    def test_paste_discovery_requires_login_and_never_saves_or_transfers(self):
        payload = {'source_id': 'swangpan', 'content': '示例剧\n连载中 共24集 更新至8集\nhttps://pan.quark.cn/s/example', 'url': ''}
        self.assertEqual(self.request('/api/resources/parse', payload)[0], 401)
        self.setup_admin()
        self.assertEqual(self.request('/api/resources/parse', payload, **{'X-CSRF-Token': 'wrong'})[0], 403)
        code, detail = self.request('/api/resources/parse', payload)
        self.assertEqual(code, 200)
        self.assertEqual(detail['analysis']['latest_episode'], 8)
        self.assertEqual(detail['quark_url'], 'https://pan.quark.cn/s/example')
        self.assertEqual(self.server.app.resources.list()['total'], 0)
        self.assertFalse(detail['submitted'])
        self.assertEqual(self.request('/api/resources/parse', {**payload, 'source_id': 'missing'})[0], 400)

    def test_resource_source_check_requires_csrf_and_returns_read_only_health(self):
        self.assertEqual(self.request('/api/resource-sources/check', {'source_id': 'swangpan'})[0], 401)
        self.setup_admin()
        self.assertEqual(self.request('/api/resource-sources/check', {'source_id': 'swangpan'}, **{'X-CSRF-Token': 'wrong'})[0], 403)
        with patch('film_share.web_services.resource_discovery.probe', return_value={'source_id': 'swangpan', 'status': 'available'}):
            status, result = self.request('/api/resource-sources/check', {'source_id': 'swangpan'})
        self.assertEqual(status, 200)
        self.assertEqual(result['status'], 'available')

    def test_candidate_routes_are_authenticated_and_reject_ambiguous_queries(self):
        self.assertEqual(self.request('/api/resources/candidates')[0], 401)
        self.assertEqual(self.request('/api/resource-sources/health')[0], 401)
        self.setup_admin()
        expected = {'items': [], 'total': 0, 'page': 2, 'page_size': 20}
        with patch.object(self.server.app, 'discovery_candidates', return_value=expected, create=True) as reader:
            self.assertEqual(self.request('/api/resources/candidates?search=fixture&drive=quark&status=new&page=2'), (200, expected))
            reader.assert_called_once_with(search='fixture', drive='quark', status='new', page=2)
            reader.reset_mock()
            for query in ('page=1&page=2', 'unknown=1', 'page=invalid', 'search=a&search=b'):
                self.assertEqual(self.request('/api/resources/candidates?' + query)[0], 400)
            reader.assert_not_called()
        payload = {'id': 1, 'status': 'ignored'}
        with patch.object(self.server.app, 'discovery_candidate_status', return_value={'id': 1, 'status': 'ignored'}, create=True) as change:
            self.assertEqual(self.request('/api/resources/candidates/status', payload, **{'X-CSRF-Token': 'wrong'})[0], 403)
            change.assert_not_called()
            self.assertEqual(self.request('/api/resources/candidates/status', payload)[0], 200)
            change.assert_called_once_with(payload)

    def test_candidate_prefill_requires_authentication_csrf_and_stays_read_only(self):
        payload = {'id': 1}
        self.assertEqual(self.request('/api/resources/candidates/prefill', payload)[0], 401)
        self.setup_admin()
        with patch.object(self.server.app, 'prefill_discovery_candidate', return_value={'title':'fixture','submitted':False}) as read:
            self.assertEqual(self.request('/api/resources/candidates/prefill', payload, **{'X-CSRF-Token':'wrong'})[0], 403)
            read.assert_not_called()
            self.assertEqual(self.request('/api/resources/candidates/prefill', payload), (200, {'title':'fixture','submitted':False}))
            read.assert_called_once_with(payload)

    def test_auto_selection_routes_require_auth_csrf_and_exact_query(self):
        self.assertEqual(self.request('/api/auto-selection')[0],401)
        self.assertEqual(self.request('/api/auto-selection/run',{})[0],401)
        self.setup_admin()
        self.assertEqual(self.request('/api/auto-selection?extra=1')[0],400)
        self.assertEqual(self.request('/api/auto-selection')[0],200)
        with patch.object(self.server.app.auto_selection,'request_run',return_value={'run_id':1,'status':'running'}) as run:
            self.assertEqual(self.request('/api/auto-selection/run',{},**{'X-CSRF-Token':'wrong'})[0],403)
            run.assert_not_called()
            self.assertEqual(self.request('/api/auto-selection/run',{'unexpected':True})[0],400)
            run.assert_not_called()
            self.assertEqual(self.request('/api/auto-selection/run',{}),(200,{'run_id':1,'status':'running'}))
            run.assert_called_once_with()

    def test_health_is_minimal_and_operations_remain_authenticated(self):
        self.assertEqual(self.request('/api/health/live'), (200, {'ok': True}))
        self.assertEqual(self.request('/api/health/live?detail=1')[0], 400)
        with patch('film_share.health.readiness', return_value={'ok': False, 'components': {'database': False, 'frontend': True}}):
            code, result = self.request('/api/health/ready')
        self.assertEqual(code, 503)
        self.assertEqual(set(result), {'ok', 'components'})
        self.assertEqual(self.request('/api/operations')[0], 401)
        self.setup_admin()
        with patch('film_share.operations.operations_state', return_value={'scheduler': {'status': 'unknown'}}) as reader:
            self.assertEqual(self.request('/api/operations'), (200, {'scheduler': {'status': 'unknown'}}))
            reader.assert_called_once_with(self.server.app)
            reader.reset_mock()
            self.assertEqual(self.request('/api/operations?detail=1')[0], 400)
            reader.assert_not_called()

    def test_discovery_challenge_is_reported_as_blocked_without_false_empty_result(self):
        self.setup_admin()
        from film_share.resource_discovery import DiscoveryError
        with patch('film_share.web_services.resource_discovery.search', side_effect=DiscoveryError('网站需要浏览器验证，请粘贴页面内容', code='challenge', blocked=True)):
            status, result = self.request('/api/resources/search', {'source_id': 'swangpan', 'keyword': '示例剧'})
        self.assertEqual(status, 422)
        self.assertTrue(result['blocked'])
        self.assertEqual(result['code'], 'challenge')
        self.assertNotIn('items', result)
