"""Optional read-only Binding API for an existing cloud-auto-save v0.8.18 image.

Mount this file at /app/binding_bridge.py and run it instead of app/run.py.
All authentication and adapter credentials remain inside the original service.
"""
import inspect
import hmac
import logging
import os
import re
import runpy
import sys
from pathlib import Path


MAX_ITEMS = 10000
PAGE_SIZE = 200


def _failure(message, status):
    return {"success": False, "message": message, "data": {"complete": False}}, status


def _entry(item, baidu=False):
    if not isinstance(item, dict):
        raise ValueError("Invalid entry")
    fid = item.get("path") if baidu else item.get("fid")
    name = item.get("server_filename") if baidu else item.get("file_name")
    if baidu and not name and isinstance(fid, str):
        name = fid.rsplit("/", 1)[-1]
    if not isinstance(fid, (str, int)) or isinstance(fid, bool) or not str(fid):
        raise ValueError("Invalid identifier")
    if not isinstance(name, str) or not name or "/" in name or "\x00" in name:
        raise ValueError("Invalid name")
    if baidu and (not isinstance(fid, str) or not fid.startswith("/")):
        raise ValueError("Invalid path")
    folder = item.get("isdir") if baidu else item.get("dir", item.get("file_type") == 0)
    if folder not in (True, False, 0, 1):
        raise ValueError("Invalid type")
    size = item.get("size", 0)
    if not isinstance(size, (float, int)) or isinstance(size, bool) or size < 0:
        size = 0
    entry = {"fid": str(fid), "file_name": name, "dir": bool(folder),
             "file_type": 0 if folder else 1, "size": size}
    modified = item.get("server_mtime" if baidu else "updated_at")
    if type(modified) is int and modified > 0:
        entry["updated_at"] = modified
    return entry


def _baidu_directory(adapter, fid):
    path = "/" if fid in ("", "0", "/") else fid
    if not path.startswith("/"):
        raise ValueError("Baidu requires a path identifier")
    entries, seen = [], set()
    for page in range(1, MAX_ITEMS // PAGE_SIZE + 2):
        try:
            response = adapter._request("POST", "https://pan.baidu.com/api/list", params={
                "clienttype": "0", "app_id": "250528", "web": "1", "channel": "chunlei",
                "order": "name", "desc": "0", "num": str(PAGE_SIZE),
                "page": str(page), "dir": path})
            info = adapter._check_response(response.json())
            if not isinstance(info, dict) or info.get("errno") != 0 or not isinstance(info.get("list"), list):
                raise ValueError("Directory read failed")
            items = info["list"]
            if len(items) > PAGE_SIZE:
                raise ValueError("Invalid page")
            for item in items:
                entry = _entry(item, baidu=True)
                if entry["fid"] in seen:
                    raise ValueError("Duplicate entry")
                if len(entries) >= MAX_ITEMS:
                    return entries, False
                seen.add(entry["fid"])
                entries.append(entry)
            if len(items) < PAGE_SIZE:
                return entries, True
            if len(entries) >= MAX_ITEMS:
                return entries, False
        except Exception:
            if entries:
                return entries, False
            raise
    return entries, False


def _quark_directory(adapter, fid):
    response = adapter.ls_dir(fid or "0")
    if not isinstance(response, dict) or response.get("code") != 0:
        raise ValueError("Directory read failed")
    items = response.get("data", {}).get("list")
    if not isinstance(items, list):
        raise ValueError("Invalid directory")
    entries, seen = [], set()
    complete = len(items) <= MAX_ITEMS
    for item in items[:MAX_ITEMS]:
        try:
            entry = _entry(item)
            if entry["fid"] in seen:
                raise ValueError("Duplicate entry")
            entries.append(entry)
            seen.add(entry["fid"])
        except ValueError:
            complete = False
    total = response.get("metadata", {}).get("_total")
    if isinstance(total, int) and len(entries) < total:
        complete = False
    return entries, complete


def directory_response(env, account_name, fid="0"):
    """Validate the exact account BEFORE calling upstream's fallback resolver."""
    if not isinstance(account_name, str) or not account_name or account_name == "auto":
        return _failure("Specify an exact account name", 400)
    if not isinstance(fid, str) or "\x00" in fid:
        return _failure("Invalid directory identifier", 400)
    config = env.get("config_data", {})
    accounts = config.get("accounts", []) if isinstance(config, dict) else []
    if not isinstance(accounts, list):
        return _failure("Account configuration unavailable", 502)
    matches = [a for a in accounts if isinstance(a, dict) and a.get("name") == account_name]
    if not matches:
        return _failure("Account not found", 404)
    if len(matches) != 1:
        return _failure("Account name is ambiguous", 409)
    account = matches[0]
    if not account.get("enabled", True):
        return _failure("Account is disabled", 409)
    drive_type = account.get("drive_type", "quark")
    if drive_type not in ("baidu", "quark"):
        return _failure("Unsupported drive type", 400)
    if drive_type == "baidu" and fid not in ("", "0") and not fid.startswith("/"):
        return _failure("Baidu requires a path identifier", 400)
    try:
        adapter, resolved_type = env["get_account_by_name"](account_name)
        if adapter is None or resolved_type != drive_type:
            return _failure("Account adapter unavailable", 502)
        entries, complete = (_baidu_directory(adapter, fid) if drive_type == "baidu"
                             else _quark_directory(adapter, fid))
    except Exception:
        # Never return/log exception text, upstream messages, response bodies or cookies.
        return _failure("Remote directory read failed", 502)
    data = {"account_name": account_name, "drive_type": drive_type,
            "list": entries, "paths": [], "complete": complete}
    if not complete:
        data["reason"] = "Directory read incomplete or safety limit reached"
    return {"success": True, "data": data}, 200


def _enable_bearer_auth(env):
    """Extend live upstream authentication without changing vendor sources."""
    if env.get("_binding_bearer_auth"):
        return True
    original_login = env.get("is_login")
    if not callable(original_login) or not callable(env.get("get_login_token")):
        return False
    from flask import request

    def is_login():
        try:
            authorization = request.headers.get("Authorization")
            if authorization is None:
                return bool(original_login())
            scheme, separator, token = authorization.partition(" ")
            if not separator or scheme.lower() != "bearer" or not token or any(char.isspace() for char in token):
                return False
            # Read the original provider on each call so config reloads and
            # password changes rotate bearer authentication immediately.
            expected = env["get_login_token"]()
            return isinstance(expected, str) and bool(expected) and hmac.compare_digest(token.encode("utf-8"), expected.encode("utf-8"))
        except Exception:
            return False

    env["is_login"] = is_login
    env["_binding_bearer_auth"] = True
    return True


def register_routes(app, env):
    # The standalone file remains importable and testable without Flask installed.
    from flask import jsonify, request
    bearer_auth = _enable_bearer_auth(env)

    def authenticated():
        try:
            return bool(env["is_login"]())
        except Exception:
            return False

    def capabilities():
        if not authenticated():
            payload, status = _failure("Authentication required", 401)
        else:
            payload, status = {"success": True, "data": {
                "version": 1, "full_baidu_pagination": True, "bearer_auth": bearer_auth,
                "followup_management": os.environ.get('BINDING_FOLLOWUP_BRIDGE') == '1',
                "owned_shares": os.environ.get('BINDING_FOLLOWUP_BRIDGE') == '1',
                "existing_share_lookup": os.environ.get('BINDING_FOLLOWUP_BRIDGE') == '1',
                "permanent_share_files": os.environ.get('BINDING_FOLLOWUP_BRIDGE') == '1',
                "share_statistics": os.environ.get('BINDING_FOLLOWUP_BRIDGE') == '1'}}, 200
        return jsonify(payload), status

    def directory():
        if not authenticated():
            payload, status = _failure("Authentication required", 401)
        else:
            payload, status = directory_response(env, request.args.get("account_name", ""),
                                                 request.args.get("fid", "0"))
        return jsonify(payload), status

    app.add_url_rule("/api/binding/capabilities", "binding_capabilities", capabilities, methods=["GET"])
    app.add_url_rule("/api/binding/directory", "binding_directory", directory, methods=["GET"])


class QueryFreeAccessLog(logging.Filter):
    """Remove URL queries from Werkzeug access messages, including auth tokens."""
    def filter(self, record):
        record.msg = re.sub(r"(\b(?:GET|POST|HEAD|OPTIONS|PUT|PATCH|DELETE) [^\s?]+)\?[^\s]*",
                            r"\1", record.getMessage())
        record.args = ()
        return True


def main(source="/app/app/run.py"):
    from flask import Flask

    original_run = Flask.run

    def run_with_bridge(app, *args, **kwargs):
        # app.run is called by run.py only after init/reload_tasks. Capture that
        # live globals mapping; config reloads subsequently replace config_data.
        frame = inspect.currentframe().f_back
        try:
            env = frame.f_globals
        finally:
            del frame
        register_routes(app, env)
        from integrations.cas_admin_bridge import register_routes as register_admin_routes
        register_admin_routes(app, env)
        if os.environ.get('BINDING_FOLLOWUP_BRIDGE') == '1':
            from integrations.cas_followup_bridge import register_routes as register_followup_routes
            register_followup_routes(app, env)
            from integrations.cas_share_bridge import register_routes as register_share_routes
            register_share_routes(app, env)
            from integrations.cas_share_stats_bridge import register_routes as register_statistics_routes
            register_statistics_routes(app, env)
        logging.getLogger("werkzeug").addFilter(QueryFreeAccessLog())
        # A Werkzeug reloader could restart run.py directly and drop the bridge;
        # CAS also initializes schedulers before run(). Keep a single process.
        kwargs["use_reloader"] = False
        return original_run(app, *args, **kwargs)

    source = str(Path(source).resolve())
    # Match python ./app/run.py's script directory for original module imports.
    sys.path.insert(0, str(Path(source).parent))
    Flask.run = run_with_bridge
    try:
        runpy.run_path(source, run_name="__main__")
    finally:
        Flask.run = original_run


if __name__ == "__main__":
    main()
