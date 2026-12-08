"""Bridge contract tests use fake upstream objects; Flask is optional locally."""
import importlib.util
import logging
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location(
    "cas_binding_bridge", Path(__file__).parents[1] / "integrations/cas_binding_bridge.py")
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)


class Baidu:
    def __init__(self, pages):
        self.pages = pages
        self.calls = []
        self.checked = 0

    def _request(self, method, url, params):
        self.calls.append((method, url, params))
        value = self.pages[int(params["page"]) - 1]
        if isinstance(value, Exception):
            raise value
        return types.SimpleNamespace(json=lambda: value)

    def _check_response(self, value):
        self.checked += 1
        return value


def item(i):
    return {"path": f"/目录/{i}", "server_filename": str(i), "isdir": i % 2,
            "size": i, "cookie": "secret", "share_fid_token": "secret"}


class BridgeTests(unittest.TestCase):
    def test_file_entries_forward_only_provider_modification_field(self):
        baidu = bridge._entry({'path': '/abc', 'isdir': 0, 'server_mtime': 1700000000,
                               'local_mtime': 1900000000}, baidu=True)
        quark = bridge._entry({'fid': 'f', 'file_name': 'abc', 'dir': False, 'updated_at': 1700000000123})
        self.assertEqual(baidu['updated_at'], 1700000000)
        self.assertEqual(quark['updated_at'], 1700000000123)

    def env(self, adapter, drive="baidu", accounts=None):
        self.resolved = []
        def resolve(name):
            self.resolved.append(name)
            return adapter, drive
        return {"config_data": {"accounts": accounts if accounts is not None else [
            {"name": "exact", "drive_type": drive, "enabled": True}]},
            "get_account_by_name": resolve, "is_login": lambda: True}

    def test_baidu_pages_over_native_200_limit_and_safe_fields(self):
        adapter = Baidu([{"errno": 0, "list": [item(i) for i in range(200)]},
                         {"errno": 0, "list": [item(200)]}])
        payload, status = bridge.directory_response(self.env(adapter), "exact", "0")
        self.assertEqual(status, 200)
        data = payload["data"]
        self.assertEqual((data["account_name"], data["drive_type"]), ("exact", "baidu"))
        self.assertTrue(data["complete"])
        self.assertEqual(len(data["list"]), 201)
        self.assertEqual(adapter.checked, 2)
        for number, (method, url, params) in enumerate(adapter.calls, 1):
            self.assertEqual((method, url), ("POST", "https://pan.baidu.com/api/list"))
            self.assertEqual((params["page"], params["num"], params["dir"]),
                             (str(number), "200", "/"))
        self.assertEqual(data["list"][1]["fid"], "/目录/1")
        self.assertTrue(data["list"][1]["dir"])
        self.assertNotIn("secret", str(payload))

    def test_failures_after_first_page_keep_partial_and_mark_incomplete(self):
        for second in (RuntimeError("cookie=secret"), {"errno": -6, "errmsg": "secret"}):
            adapter = Baidu([{"errno": 0, "list": [item(i) for i in range(200)]}, second])
            payload, status = bridge.directory_response(self.env(adapter), "exact", "/目录")
            self.assertEqual(status, 200)
            self.assertFalse(payload["data"]["complete"])
            self.assertEqual(len(payload["data"]["list"]), 200)
            self.assertNotIn("secret", str(payload))

    def test_initial_failure_is_sanitized_and_not_an_empty_success(self):
        payload, status = bridge.directory_response(self.env(Baidu([RuntimeError("secret")])), "exact", "0")
        self.assertEqual(status, 502)
        self.assertFalse(payload["success"])
        self.assertNotIn("secret", str(payload))

    def test_safety_cap_does_not_claim_completion(self):
        adapter = Baidu([{"errno": 0, "list": [item(i) for i in range(200)]}])
        with patch.object(bridge, "MAX_ITEMS", 200):
            payload, status = bridge.directory_response(self.env(adapter), "exact", "0")
        self.assertEqual(status, 200)
        self.assertFalse(payload["data"]["complete"])

    def test_account_validation_prevents_upstream_default_fallback(self):
        for accounts, name in (([], "exact"), ([{"name": "other"}], "exact"),
                               ([{"name": "exact", "enabled": False}], "exact"),
                               ([{"name": "exact"}, {"name": "exact"}], "exact"),
                               ([{"name": "exact", "drive_type": "aliyun"}], "exact"),
                               ([{"name": "auto"}], "auto"), ([{"name": "exact"}], "")):
            with self.subTest(accounts=accounts, name=name):
                payload, status = bridge.directory_response(self.env(None, accounts=accounts), name, "0")
                self.assertFalse(payload["success"])
                self.assertGreaterEqual(status, 400)
                self.assertEqual(self.resolved, [])

    def test_resolved_wrong_drive_is_rejected(self):
        env = self.env(None, "quark", [{"name": "exact", "drive_type": "baidu"}])
        self.assertEqual(bridge.directory_response(env, "exact", "0")[1], 502)

    def test_quark_uses_full_existing_listing_and_strips_extras(self):
        calls = []
        def ls_dir(fid):
            calls.append(fid)
            return {"code": 0, "data": {"list": [
                {"fid": "123", "file_name": "电影.mkv", "dir": False, "size": 42,
                 "cookie": "secret", "share_fid_token": "secret"}]}, "metadata": {"_total": 1}}
        payload, status = bridge.directory_response(self.env(types.SimpleNamespace(ls_dir=ls_dir), "quark"), "exact", "12")
        self.assertEqual((status, calls), (200, ["12"]))
        self.assertTrue(payload["data"]["complete"])
        self.assertNotIn("secret", str(payload))

    def test_auth_applies_to_both_endpoints_before_account_lookup(self):
        env = self.env(None)
        env["is_login"] = lambda: False
        app = FakeApp()
        with patch.dict(sys.modules, {"flask": types.SimpleNamespace(
                jsonify=lambda x: x, request=types.SimpleNamespace(args={"account_name": "exact"}))}):
            bridge.register_routes(app, env)
            for route in app.routes.values():
                payload, status = route()
                self.assertEqual(status, 401)
                self.assertFalse(payload["success"])
        self.assertEqual(self.resolved, [])

    def test_capabilities_and_routes_are_read_only(self):
        app = FakeApp()
        with patch.dict(sys.modules, {"flask": types.SimpleNamespace(jsonify=lambda x: x, request=None)}):
            bridge.register_routes(app, self.env(None))
            payload, status = app.routes["/api/binding/capabilities"]()
        self.assertEqual(status, 200)
        self.assertEqual(payload["data"]["version"], 1)
        self.assertIs(payload["data"]["full_baidu_pagination"], True)
        self.assertEqual(app.methods, [["GET"], ["GET"]])

    def test_bearer_auth_wraps_live_login_and_capabilities_without_query_credentials(self):
        env = self.env(None)
        expected = ["fixture-private-token"]
        env["get_login_token"] = lambda: expected[0]
        legacy_calls = []
        env["is_login"] = lambda: legacy_calls.append(True) or True
        request = types.SimpleNamespace(headers={"Authorization": "Bearer fixture-private-token"}, args={})
        app = FakeApp()
        with patch.dict(sys.modules, {"flask": types.SimpleNamespace(jsonify=lambda value: value, request=request)}):
            bridge.register_routes(app, env)
            payload, status = app.routes["/api/binding/capabilities"]()
            self.assertEqual(status, 200)
            self.assertIs(payload["data"]["bearer_auth"], True)
            self.assertEqual(legacy_calls, [])
            expected[0] = "rotated-private-token"
            self.assertFalse(env["is_login"]())
            request.headers["Authorization"] = "bearer rotated-private-token"
            self.assertTrue(env["is_login"]())
            request.headers = {}
            self.assertTrue(env["is_login"]())
            self.assertEqual(legacy_calls, [True])

    def test_invalid_authorization_cannot_fall_back_to_a_valid_cookie_or_query(self):
        for authorization in ("Bearer wrong", "Basic fixture-private-token", "Bearer ", "Bearer fixture-private-token ", "Bearer fixture-private-token extra", ""):
            with self.subTest(authorization=authorization):
                env = self.env(None)
                env["get_login_token"] = lambda: "fixture-private-token"
                request = types.SimpleNamespace(headers={"Authorization": authorization}, args={"token": "fixture-private-token"})
                app = FakeApp()
                with patch.dict(sys.modules, {"flask": types.SimpleNamespace(jsonify=lambda value: value, request=request)}):
                    bridge.register_routes(app, env)
                    payload, status = app.routes["/api/binding/capabilities"]()
                self.assertEqual(status, 401)
                self.assertFalse(payload["success"])

    def test_access_log_query_is_removed(self):
        record = logging.LogRecord("werkzeug", logging.INFO, "", 0, '%s "%s" %s',
                                   ("peer", "GET /api/binding/directory?token=secret&fid=0 HTTP/1.1", 200), None)
        bridge.QueryFreeAccessLog().filter(record)
        self.assertNotIn("secret", record.getMessage())
        self.assertIn("/api/binding/directory HTTP/1.1", record.getMessage())

    def test_invalid_duplicate_pages_never_claim_full_directory(self):
        adapter = Baidu([{"errno": 0, "list": [item(i) for i in range(200)]},
                         {"errno": 0, "list": [item(0)]}])
        payload, status = bridge.directory_response(self.env(adapter), "exact", "0")
        self.assertEqual(status, 200)
        self.assertFalse(payload["data"]["complete"])
        self.assertEqual(len(payload["data"]["list"]), 200)

    def test_quark_failure_and_inconsistent_total_are_not_complete(self):
        for response in ({"code": 9, "message": "secret"},
                         {"code": 0, "data": {"list": []}, "metadata": {"_total": 5}}):
            with self.subTest(response=response):
                payload, status = bridge.directory_response(self.env(
                    types.SimpleNamespace(ls_dir=lambda fid: response), "quark"), "exact", "0")
                self.assertNotIn("secret", str(payload))
                self.assertFalse(payload["data"]["complete"])
                self.assertIn(status, (200, 502))

    def test_launcher_runs_original_main_and_installs_routes_after_initialization(self):
        runs = []
        class Flask(FakeApp):
            def run(self, **kwargs):
                runs.append((self, kwargs))
        original_run = Flask.run
        module = types.SimpleNamespace(Flask=Flask, jsonify=lambda x: x, request=None)
        source = ('from flask import Flask\n'
                  'app = Flask()\n'
                  'config_data = {}\n'
                  'def is_login(): return True\n'
                  'if __name__ == "__main__":\n'
                  '    config_data["initialized"] = True\n'
                  '    app.run(host="127.0.0.1", debug=True)\n')
        old_path = list(sys.path)
        try:
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "run.py"
                path.write_text(source, encoding="utf-8")
                with patch.dict(sys.modules, {"flask": module}):
                    bridge.main(str(path))
                    payload, status = runs[0][0].routes["/api/binding/capabilities"]()
            self.assertEqual(status, 200)
            self.assertEqual(payload["data"]["version"], 1)
            self.assertIs(Flask.run, original_run)
            self.assertFalse(runs[0][1]["use_reloader"])
        finally:
            sys.path[:] = old_path

    def test_launcher_extends_auth_for_existing_upstream_handlers(self):
        runs = []
        class Flask(FakeApp):
            def run(self, **kwargs):
                runs.append(self)
        request = types.SimpleNamespace(headers={"Authorization": "Bearer fixture-private-token"}, args={})
        module = types.SimpleNamespace(Flask=Flask, jsonify=lambda value: value, request=request)
        source = ('from flask import Flask\n'
                  'app = Flask()\n'
                  'config_data = {}\n'
                  'def get_login_token(): return "fixture-private-token"\n'
                  'def is_login(): return False\n'
                  'def native(): return {"logged_in": is_login()}\n'
                  'app.add_url_rule("/data", "data", native, methods=["GET"])\n'
                  'if __name__ == "__main__": app.run()\n')
        old_path = list(sys.path)
        try:
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "run.py"
                path.write_text(source, encoding="utf-8")
                with patch.dict(sys.modules, {"flask": module}):
                    bridge.main(str(path))
                    self.assertTrue(runs[0].routes["/data"]()["logged_in"])
                    request.headers["Authorization"] = "Bearer wrong-token"
                    self.assertFalse(runs[0].routes["/data"]()["logged_in"])
        finally:
            sys.path[:] = old_path


class FakeApp:
    def __init__(self):
        self.routes = {}
        self.methods = []

    def add_url_rule(self, path, endpoint, view_func, methods):
        self.routes[path] = view_func
        self.methods.append(methods)


if __name__ == "__main__":
    unittest.main()
