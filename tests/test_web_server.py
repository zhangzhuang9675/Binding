import http.client
import json
import tempfile
import threading
import unittest

from film_share.web_server import create_server


class WebServerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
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

    def test_csrf_origin_and_host_are_checked(self):
        self.setup_admin()
        self.assertEqual(self.request("/api/settings", {}, **{"X-CSRF-Token": "wrong"})[0], 403)
        self.assertEqual(self.request("/api/settings", {}, Origin="http://evil.example")[0], 403)
        self.assertEqual(self.request("/api/state", Host="evil.example")[0], 403)

    def test_http_settings_save_and_bad_input_are_sanitized(self):
        self.setup_admin()
        self.assertEqual(self.request("/api/settings", {"cas_token": "private-token-value"})[0], 200)
        code, state = self.request("/api/state")
        self.assertEqual(code, 200)
        self.assertNotIn("private-token-value", str(state))
        self.assertEqual(self.request("/api/groups", [1, 2])[0], 400)
        self.assertEqual(self.request("/api/groups", {"channel": "note"})[0], 400)
        self.assertEqual(self.request("/api/unknown", {})[0], 404)

    def test_static_traversal_is_not_served(self):
        self.assertEqual(self.request("/../web.sqlite3")[0], 404)
        self.assertEqual(self.request("/api/../web.sqlite3")[0], 404)

    def test_delivery_queue_is_per_target_and_tracks_result(self):
        self.setup_admin()
        code, group = self.request("/api/groups", {"channel": "qq", "identifier": "100", "name": "QQ群", "enabled": True})
        self.assertEqual(code, 200)
        code, jobs = self.request("/api/delivery/enqueue", {"message": {"title": "示例剧", "text": "更新到 1 集"}})
        self.assertEqual(code, 200)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["target_identifier"], "100")
        self.assertEqual(self.request("/api/delivery")[1][0]["status"], "pending")
        code, job = self.request("/api/delivery/claim", {"id": jobs[0]["id"]})
        self.assertEqual((code, job["status"]), (200, "sending"))
        code, job = self.request("/api/delivery/finish", {"id": jobs[0]["id"], "status": "sent"})
        self.assertEqual((code, job["status"]), (200, "sent"))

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
