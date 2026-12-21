"""Same-origin local administration server with password and CSRF protection."""
import hashlib
import hmac
import json
import mimetypes
import secrets
import sqlite3
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from .cas_client import CasError
from .web_services import WebApp
from .web_store import WebStore
from .engine_proxy import proxy_request
from .resource_progress import analyze
from .source_link_status import source_link_status, validate_manual_retry
from .registration_transfer_review import review_transfer
from .resources import Resources
from .agent_health import AgentBusy
from .resource_discovery import DiscoveryError


STATIC = Path(__file__).with_name("static")
MAX_BODY = 2 * 1024 * 1024
AGENT_POST_ROUTES = ('/api/agent/finish', '/api/agent/recover', '/api/agent/heartbeat',
                     '/api/agent/xiaohongshu/report', '/api/agent/xiaohongshu/finish')


def password_hash(password, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 600000).hex()
    return f"{salt}:{digest}"


def create_server(host="127.0.0.1", port=18679, data_dir="data"):
    app = WebApp(data_dir)
    lock = threading.RLock()
    attempts = []
    engine_refresh_lock = threading.Lock()

    def link_resource_task(payload):
        """Confirm a selected task through the Task 1 association adapter.

        WebApp may provide a richer method once the association store is
        wired into the service layer. This fallback keeps the endpoint useful
        for deployments where only the store is present and never accepts a
        task payload from the browser as authoritative.
        """
        method = getattr(app, 'link_resource_task', None)
        if callable(method):
            return method(payload)
        if not isinstance(payload, dict) or set(payload) != {'resource_id', 'task_index', 'task_key'}:
            raise ValueError('请选择资源和当前任务')
        resource_id = payload['resource_id']
        index = payload['task_index']
        expected_key = payload['task_key']
        if type(resource_id) is not int or resource_id < 1 or type(index) is not int or index < 0 or not isinstance(expected_key, str):
            raise ValueError('资源或任务标识不正确')
        links = getattr(app, 'transfer_links', None)
        if links is None or not callable(getattr(links, 'task_reader', None)):
            raise ValueError('当前版本尚未启用任务关联')
        data = links.task_reader()
        tasks = data.get('tasklist', []) if isinstance(data, dict) else data
        if not isinstance(tasks, (list, tuple)) or index >= len(tasks):
            raise ValueError('任务已变化，请刷新任务列表后重新选择')
        task = tasks[index]
        actual_key = links.task_key(task) if callable(getattr(links, 'task_key', None)) else ''
        if expected_key != actual_key:
            raise ValueError('任务已变化，请刷新任务列表后重新选择')
        resource = app.resources.get(resource_id)
        return links.confirm(resource_id, resource['work_key'], task, expected_key)

    def authentication_state(store):
        # Both values come from one SQLite statement/snapshot. They identify
        # the exact credentials verified, including across external recovery.
        settings = store.settings()
        return settings.get('admin_password'), settings.get('admin_session_version', '')

    def refresh_after_update():
        def refresh():
            # Coalesce simultaneous original-UI saves, never block its response on a scan.
            if not engine_refresh_lock.acquire(blocking=False):
                return
            try:
                app.refresh_engine()
            except (ValueError, CasError, OSError, sqlite3.Error):
                pass
            finally:
                engine_refresh_lock.release()
        threading.Thread(target=refresh, daemon=True, name='binding-engine-updated').start()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            # Do not log request bodies, URL queries, credentials, or private paths.
            pass

        @staticmethod
        def query_values(parsed, allowed, message):
            query = parse_qs(parsed.query, keep_blank_values=True)
            if set(query) - set(allowed) or any(len(values) != 1 for values in query.values()):
                raise ValueError(message)
            return query

        def respond(self, status, data, cookie=None, content_type="application/json; charset=utf-8", *, engine=False, script_hashes=(), extra_headers=None):
            raw = json.dumps(data, ensure_ascii=False).encode("utf-8") if isinstance(data, (dict, list)) else data
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "SAMEORIGIN" if engine else "DENY")
            policy = ("default-src 'self'; script-src 'self' 'unsafe-eval' " + ' '.join(script_hashes) + "; style-src 'self' 'unsafe-inline'; img-src 'self' data: https:; connect-src 'self' https:; frame-ancestors 'self'; base-uri 'self'; form-action 'self'" if engine else "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
            self.send_header("Content-Security-Policy", policy)
            for key, value in (extra_headers or {}).items():
                self.send_header(key, value)
            if cookie:
                self.send_header("Set-Cookie", cookie)
            self.end_headers()
            self.wfile.write(raw)
            self.wfile.flush()
            if status >= 400:
                self.drain_rejected_post()

        def read_post_body(self, length):
            self._post_body_read = True
            return self.rfile.read(length)

        def drain_rejected_post(self):
            # Closing with unread POST bytes can reset a Windows connection
            # before the client receives the rejection. Send the response first,
            # then drain only a bounded body with an absolute short deadline.
            if self.command != 'POST' or getattr(self, '_post_body_read', False):
                return
            try:
                remaining = int(self.headers.get('Content-Length', '0'))
            except ValueError:
                return
            if not 0 < remaining <= MAX_BODY or self.headers.get('Transfer-Encoding'):
                return
            previous_timeout = self.connection.gettimeout()
            deadline = time.monotonic() + .25
            try:
                while remaining > 0:
                    timeout = deadline - time.monotonic()
                    if timeout <= 0:
                        break
                    self.connection.settimeout(timeout)
                    chunk = self.rfile.read1(min(65536, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
            except OSError:
                pass
            finally:
                self.connection.settimeout(previous_timeout)

        def valid_host(self):
            return self.headers.get("Host") in {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}

        def current_session(self):
            try:
                cookies = SimpleCookie(self.headers.get("Cookie", ""))
                sid = cookies["binding_session"].value if "binding_session" in cookies else ""
            except Exception:
                return None
            with lock, WebStore(app.web_path) as store, store.db:
                now = time.time()
                if store.db.execute(
                        'SELECT 1 FROM admin_sessions WHERE expires_at <= ? LIMIT 1',
                        (now,)).fetchone():
                    store.db.execute('DELETE FROM admin_sessions WHERE expires_at <= ?', (now,))
                row = store.db.execute(
                    "SELECT session_id,csrf,expires_at,password_hash,session_version "
                    "FROM admin_sessions WHERE session_id=?",
                    (sid,)).fetchone()
                if not row:
                    return None
                password, version = authentication_state(store)
                if (row['expires_at'] > now
                        and isinstance(password, str) and isinstance(version, str)
                        and hmac.compare_digest(row['session_version'], version)
                        and hmac.compare_digest(row['password_hash'], password)):
                    return {"id": row['session_id'], "csrf": row['csrf'],
                            "expires": row['expires_at'],
                            "password_hash": row['password_hash'],
                            "version": row['session_version']}
                store.db.execute('DELETE FROM admin_sessions WHERE session_id=?', (sid,))
            return None

        def needs_setup(self):
            with WebStore(app.web_path) as store:
                return "admin_password" not in store.settings()

        def redirect_loopback_alias(self, parsed):
            """Keep browser sessions on the documented localhost origin.

            Browsers scope host-only cookies to either ``localhost`` or
            ``127.0.0.1``. Redirecting an unauthenticated page navigation
            from the numeric loopback alias prevents a login performed on one
            alias from appearing to disappear when the page is reopened on
            the other. API and engine requests stay on their original origin
            so callers receive their normal authentication response.
            """
            host = self.headers.get("Host", "")
            if (not host.startswith("127.0.0.1:")
                    or parsed.path not in ("/", "/index.html")
                    or parsed.path.startswith(("/api/", "/transfer/"))):
                return False
            if self.current_session():
                return False
            location = f"http://localhost:{self.server.server_port}{self.path}"
            self.send_response(307)
            self.send_header("Location", location)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return True

        def start_session(self, verified):
            sid, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            now = time.time()
            expires = now + 12 * 3600
            with WebStore(app.web_path) as store, store.db:
                if authentication_state(store) != verified:
                    return self.respond(401, {"error": "管理密码已变化，请使用当前密码重新登录"})
                # Keep the historical single-session behavior while storing
                # the session outside the server process. A supervisor or
                # service restart therefore does not log the user out.
                store.db.execute('DELETE FROM admin_sessions')
                store.db.execute(
                    "INSERT INTO admin_sessions(session_id,csrf,expires_at,password_hash,session_version) "
                    "VALUES (?,?,?,?,?)",
                    (sid, csrf, expires, verified[0], verified[1]))
            self.respond(200, {"authenticated": True, "needs_setup": False, "csrf": csrf},
                         f"binding_session={sid}; HttpOnly; SameSite=Strict; Path=/; Max-Age=43200")

        def invalidate_sessions(self):
            with lock, WebStore(app.web_path) as store, store.db:
                store.db.execute('DELETE FROM admin_sessions')

        def change_password(self, payload, session):
            current = payload.get("current_password")
            new = payload.get("new_password")
            confirm = payload.get("confirm_password")
            if not all(isinstance(value, str) for value in (current, new, confirm)):
                raise ValueError("密码字段格式不正确")
            if not 8 <= len(new) <= 200:
                raise ValueError("新密码需要 8–200 个字符")
            if new != confirm:
                raise ValueError("两次输入的新密码不一致")
            with WebStore(app.web_path) as store:
                verified = authentication_state(store)
                saved = verified[0]
                if verified != (session.get('password_hash'), session.get('version', '')):
                    raise ValueError("管理密码已变化，请重新登录后操作")
                if not isinstance(saved, str) or ":" not in saved or not hmac.compare_digest(saved, password_hash(current, saved.split(":", 1)[0])):
                    raise ValueError("当前密码不正确")
                # Expensive hashing holds no database write lock. Compare the
                # verified pair again inside the short atomic write, so a
                # console reset or another web change cannot be overwritten.
                replacement = password_hash(new)
                with store.db:
                    store.db.execute('BEGIN IMMEDIATE')
                    if authentication_state(store) != verified:
                        raise ValueError("管理密码已变化，请重新登录后操作")
                    store.db.executemany(
                        "INSERT INTO settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        ((key, json.dumps(value)) for key, value in {
                            'admin_password': replacement,
                            'admin_session_version': secrets.token_urlsafe(32),
                        }.items()))
                    store.db.execute("INSERT INTO activity(action,detail) VALUES (?,?)", ('auth', '已修改管理密码'))
            self.invalidate_sessions()
            return self.respond(200, {"authenticated": False, "changed": True}, "binding_session=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0")

        def do_GET(self):
            if not self.valid_host():
                return self.respond(403, {"error": "访问地址不受支持，请使用本机 localhost 地址"})
            parsed = urlsplit(self.path)
            if self.redirect_loopback_alias(parsed):
                return
            if parsed.path in ('/api/health/live', '/api/health/ready'):
                if parsed.query:
                    return self.respond(400, {'error': '健康检查不接受查询参数'})
                if parsed.path.endswith('/live'):
                    return self.respond(200, {'ok': True})
                from .health import readiness
                result = readiness(app, STATIC)
                return self.respond(200 if result['ok'] else 503, result)
            if parsed.path in ("/api/agent/next", "/api/agent/xiaohongshu/command"):
                token = self.headers.get("Authorization", "")
                token = token[7:] if token.startswith("Bearer ") else ""
                if not app.sender_agent_authorized(token):
                    return self.respond(401, {"error": "本机执行端未配对或令牌已失效"})
                try:
                    owner = self.headers.get('X-Binding-Agent-ID', '')
                    if parsed.path == '/api/agent/xiaohongshu/command':
                        command = app.agent_health.perform(owner, lambda db: app.xiaohongshu.take(db, owner))
                        return self.respond(200, {'command': command})
                    values = parse_qs(parsed.query, keep_blank_values=True).get("job_id")
                    if values is not None:
                        if len(values) != 1 or not values[0].isdigit() or int(values[0]) < 1:
                            raise ValueError("任务标识不正确")
                        job = app.agent_health.perform(owner, lambda db: app.deliveries.claim(int(values[0]), db=db, can_claim=app.allow_delivery_job))
                    else:
                        job = app.agent_health.perform(owner, lambda db: app.deliveries.claim_next(db=db, can_claim=app.allow_delivery_job))
                    return self.respond(200, {"job": job})
                except AgentBusy as error:
                    return self.respond(409, {"error": str(error)})
                except ValueError as error:
                    return self.respond(400, {"error": str(error)})
            if parsed.path.startswith(('/transfer/', '/api/engine/')):
                session = self.current_session()
                if not session:
                    return self.respond(401, {'error': '请先登录 Binding 管理后台'})
                return proxy_request(self, app.engine, session, run_store=app.engine_runs)
            if ".." in unquote(parsed.path).replace("\\", "/").split("/"):
                return self.respond(404, {"error": "页面不存在"})
            if parsed.path == "/api/session":
                if parsed.query:
                    return self.respond(400, {"error": "会话接口不接受查询参数"})
                session = self.current_session()
                return self.respond(200, {"authenticated": bool(session), "needs_setup": self.needs_setup(), "csrf": session["csrf"] if session else ""})
            if parsed.path.startswith("/api/"):
                if not self.current_session():
                    return self.respond(401, {"error": "请先登录管理后台"})
                try:
                    if parsed.path == "/api/state":
                        if parsed.query:
                            raise ValueError('状态接口不接受查询参数')
                        return self.respond(200, app.state())
                    if parsed.path == '/api/migration-associations':
                        if parsed.query:
                            raise ValueError('迁移核对不接受查询参数')
                        return self.respond(200, app.migration_associations())
                    if parsed.path == '/api/operations':
                        if parsed.query:
                            raise ValueError('运行状态不接受查询参数')
                        from .operations import operations_state
                        return self.respond(200, operations_state(app))
                    if parsed.path == '/api/resource-sources/health':
                        if parsed.query:
                            raise ValueError('来源状态不接受查询参数')
                        return self.respond(200, app.resource_source_health())
                    if parsed.path == '/api/resources/candidates':
                        query = parse_qs(parsed.query, keep_blank_values=True)
                        if set(query) - {'search', 'drive', 'status', 'page'} or any(len(values) != 1 for values in query.values()):
                            raise ValueError('候选筛选参数不正确')
                        return self.respond(200, app.discovery_candidates(
                            search=query.get('search', [''])[0], drive=query.get('drive', [''])[0],
                            status=query.get('status', [''])[0], page=int(query.get('page', ['1'])[0])))
                    if parsed.path == "/api/inventory":
                        query = self.query_values(parsed, {'search', 'page'}, '目录查询参数不正确')
                        return self.respond(200, app.inventory(query.get("search", [""])[0], int(query.get("page", ["1"])[0])))
                    if parsed.path == '/api/inventory/tree':
                        query = self.query_values(parsed, {'search', 'drive', 'account', 'parent'}, '目录树查询参数不正确')
                        return self.respond(200, app.inventory_tree(
                            search=query.get('search', [''])[0], drive=query.get('drive', [None])[0],
                            account=query.get('account', [None])[0], parent=query.get('parent', ['/'])[0]))
                    if parsed.path == '/api/resources':
                        query = self.query_values(parsed, {'search', 'page'}, '作品查询参数不正确')
                        return self.respond(200, app.resource_list(query.get('search', [''])[0], int(query.get('page', ['1'])[0])))
                    if parsed.path == '/api/resources/titles':
                        if parsed.query:
                            raise ValueError('片名列表不接受查询参数')
                        return self.respond(200, app.resource_titles())
                    if parsed.path == '/api/auto-selection':
                        if parsed.query:
                            raise ValueError('自动选片状态不接受查询参数')
                        return self.respond(200, app.auto_selection.state())
                    if parsed.path == '/api/resources/prefill':
                        query = parse_qs(parsed.query, keep_blank_values=True)
                        if set(query) != {'title'} or len(query['title']) != 1:
                            raise ValueError('请选择一条正式片名')
                        return self.respond(200, app.resource_prefill(query['title'][0]))
                    if parsed.path == '/api/work-associations':
                        query = parse_qs(parsed.query, keep_blank_values=True)
                        if set(query) != {'work_key'} or len(query['work_key']) != 1:
                            raise ValueError('请选择一部作品')
                        resolver = getattr(app, 'work_associations', None)
                        if resolver is None:
                            return self.respond(200, {'work_key': query['work_key'][0], 'resources': [],
                                                      'tasks': [], 'followups': [], 'notifications': [],
                                                      'shares': []})
                        return self.respond(200, resolver(query['work_key'][0]))
                    if parsed.path == '/api/followups':
                        query = parse_qs(parsed.query, keep_blank_values=True)
                        if parsed.query and (set(query) != {'work_key'} or len(query['work_key']) != 1
                            or not Resources._valid_work_key(query['work_key'][0])):
                            raise ValueError('请选择一部作品')
                        if query:
                            return self.respond(200, app.followups.state(work_key=query['work_key'][0]))
                        return self.respond(200, app.followups.state())
                    if parsed.path == '/api/followups/tasks':
                        query = parse_qs(parsed.query, keep_blank_values=True)
                        if set(query) - {'resource_id'} or len(query.get('resource_id', [])) > 1:
                            raise ValueError('追更任务查询参数不正确')
                        resource_id = None
                        if query.get('resource_id'):
                            try:
                                resource_id = int(query['resource_id'][0])
                            except ValueError:
                                raise ValueError('资源标识不正确') from None
                        resolver = getattr(app, 'followup_tasks', None)
                        return self.respond(200, resolver(resource_id) if resolver else app.followups.tasks())
                    if parsed.path == '/api/update-notifications':
                        query = parse_qs(parsed.query, keep_blank_values=True)
                        if parsed.query and (set(query) != {'work_key'} or len(query['work_key']) != 1
                            or not Resources._valid_work_key(query['work_key'][0])):
                            raise ValueError('请选择一部作品')
                        work_key = query.get('work_key', [None])[0]
                        resolver = getattr(app, 'update_notification_state', None)
                        if work_key is not None:
                            return self.respond(200, resolver(work_key=work_key) if resolver else app.update_notifications.state(work_key=work_key))
                        return self.respond(200, resolver() if resolver else app.update_notifications.state())
                    if parsed.path == '/api/delivery':
                        if not parsed.query:
                            return self.respond(200, app.delivery_list())
                        query = self.query_values(parsed, {'page', 'page_size', 'status', 'channel', 'q', 'id'}, '发送队列查询参数不正确')
                        page = int(query.get('page', ['1'])[0])
                        page_size = int(query.get('page_size', ['50'])[0])
                        one = lambda key: query.get(key, [''])[0]
                        return self.respond(200, app.delivery_page(page=page, page_size=page_size,
                                                                   status=one('status'), channel=one('channel'),
                                                                   query_text=one('q'), job_id=int(one('id')) if 'id' in query else None))
                    if parsed.path == '/api/transfer-task-titles':
                        if parsed.query:
                            raise ValueError('任务片名查询不接受参数')
                        return self.respond(200, app.transfer_task_titles())
                    if parsed.path == '/api/transfer-runs':
                        query = self.query_values(parsed, {'work_key', 'limit'}, '运行记录查询参数不正确')
                        work_key = query.get('work_key', [None])[0]
                        limit = int(query.get('limit', ['100'])[0])
                        return self.respond(200, {'items': app.transfer_runs.list(work_key=work_key, limit=limit)})
                    if parsed.path == '/api/engine-runs':
                        query = parse_qs(parsed.query, keep_blank_values=True)
                        if set(query) - {'limit'} or any(len(values) != 1 for values in query.values()):
                            raise ValueError('引擎运行记录查询参数不正确')
                        limit = int(query.get('limit', ['20'])[0])
                        return self.respond(200, {'items': app.engine_runs.list(limit=limit)})
                    if parsed.path.startswith('/api/engine-runs/'):
                        if parsed.query:
                            raise ValueError('引擎运行记录详情不接受查询参数')
                        raw_id = parsed.path.rsplit('/', 1)[-1]
                        if not raw_id.isdigit() or int(raw_id) < 1:
                            raise ValueError('运行记录标识不正确')
                        item = app.engine_runs.get(int(raw_id))
                        if item is None:
                            return self.respond(404, {'error': '引擎运行记录不存在'})
                        return self.respond(200, item)
                    if parsed.path.startswith('/api/transfer-runs/'):
                        if parsed.query:
                            raise ValueError('运行记录详情不接受查询参数')
                        raw_id = parsed.path.rsplit('/', 1)[-1]
                        if not raw_id.isdigit() or int(raw_id) < 1:
                            raise ValueError('运行记录标识不正确')
                        item = app.transfer_runs.get(int(raw_id), include_events=True)
                        if item is None:
                            return self.respond(404, {'error': '运行记录不存在'})
                        return self.respond(200, item)
                except (ValueError, TypeError):
                    return self.respond(400, {"error": "查询参数不正确"})
                except (OSError, sqlite3.Error):
                    return self.respond(500, {"error": "无法读取本地数据，请检查数据目录"})
                except CasError:
                    return self.respond(502, {'error': '无法读取转存任务，请检查服务连接'})
                return self.respond(404, {"error": "接口不存在"})
            relative = unquote(parsed.path).lstrip("/") or "index.html"
            path = (STATIC / relative).resolve()
            if not path.is_relative_to(STATIC.resolve()) or not path.is_file():
                return self.respond(404, {"error": "页面不存在；本地首次运行请先构建网页"})
            content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            if path.suffix in (".js", ".css", ".html"):
                content_type = {".js": "text/javascript", ".css": "text/css", ".html": "text/html"}[path.suffix] + "; charset=utf-8"
            self.respond(200, path.read_bytes(), content_type=content_type)

        def do_POST(self):
            self._post_body_read = False
            route = urlsplit(self.path).path
            if not self.valid_host():
                return self.respond(403, {"error": "请求来源不受支持，请使用本机地址"})
            if route not in AGENT_POST_ROUTES and self.headers.get("Origin") != "http://" + self.headers.get("Host", ""):
                return self.respond(403, {"error": "请求来源不受支持，请刷新本机管理页面"})
            if route in AGENT_POST_ROUTES:
                token = self.headers.get("Authorization", "")
                token = token[7:] if token.startswith("Bearer ") else ""
                if not app.sender_agent_authorized(token):
                    return self.respond(401, {"error": "本机执行端未配对或令牌已失效"})
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                return self.respond(400, {"error": "请求长度不正确"})
            if not 0 < length <= MAX_BODY:
                return self.respond(413, {"error": "请求为空或超过 2 MiB，请拆分清单后导入"})
            if urlsplit(self.path).path.startswith(('/transfer/', '/api/engine/')) and urlsplit(self.path).path != '/api/engine/refresh':
                session = self.current_session()
                if not session:
                    return self.respond(401, {'error': '请先登录 Binding 管理后台'})
                if not hmac.compare_digest(self.headers.get('X-CSRF-Token', ''), session['csrf']):
                    return self.respond(403, {'error': '页面会话已失效，请刷新后重试'})
                body = self.read_post_body(length)
                if unquote(route) in ('/api/engine/api/binding/admin/run', '/transfer/api/binding/admin/run'):
                    try:
                        validate_manual_retry(app, json.loads(body))
                    except (ValueError, UnicodeError) as error:
                        return self.respond(400, {'error': str(error)})
                return proxy_request(self, app.engine, session, body, on_update=refresh_after_update,
                                     run_store=app.engine_runs)
            try:
                payload = json.loads(self.read_post_body(length))
                if not isinstance(payload, dict):
                    raise ValueError
            except (ValueError, UnicodeError):
                return self.respond(400, {"error": "请求必须是 JSON 对象"})
            if route in AGENT_POST_ROUTES:
                try:
                    owner = self.headers.get('X-Binding-Agent-ID', '')
                    if route == '/api/agent/xiaohongshu/report':
                        return self.respond(200, app.agent_health.perform(owner, lambda db: app.xiaohongshu.report(db, owner, payload)))
                    if route == '/api/agent/xiaohongshu/finish':
                        return self.respond(200, app.agent_health.perform(owner, lambda db: app.xiaohongshu.finish(db, owner, payload)))
                    if route == '/api/agent/heartbeat':
                        if owner and owner != payload.get('instance_id'):
                            raise ValueError('执行端实例标识不一致')
                        return self.respond(200, app.agent_health.heartbeat(payload))
                    if route == "/api/agent/recover":
                        if set(payload) - {'instance_id'}:
                            raise ValueError("恢复请求不接受任务参数")
                        requested_owner = payload.get('instance_id', owner)
                        if owner and owner != requested_owner:
                            raise ValueError('执行端实例标识不一致')
                        return self.respond(200, app.delivery_recover(requested_owner))
                    return self.respond(200, app.delivery_finish(payload, owner))
                except AgentBusy as error:
                    return self.respond(409, {"error": str(error)})
                except (ValueError, TypeError):
                    return self.respond(400, {"error": "发送结果格式不正确"})
            if route in ("/api/setup", "/api/login"):
                password = payload.get("password")
                if not isinstance(password, str) or not 8 <= len(password) <= 200:
                    return self.respond(400, {"error": "管理密码需要 8–200 个字符"})
                with lock:
                    now = time.monotonic()
                    attempts[:] = [stamp for stamp in attempts if stamp > now - 300]
                    if len(attempts) >= 10:
                        return self.respond(429, {"error": "尝试次数过多，请稍后再试"})
                    attempts.append(now)
                try:
                    with WebStore(app.web_path) as store:
                        verified = authentication_state(store)
                        saved = verified[0]
                        if route == "/api/setup":
                            if saved:
                                return self.respond(409, {"error": "管理密码已设置，请登录"})
                            replacement = password_hash(password)
                            version = secrets.token_urlsafe(32)
                            with store.db:
                                store.db.execute('BEGIN IMMEDIATE')
                                inserted = store.db.execute("INSERT OR IGNORE INTO settings VALUES ('admin_password',?)", (json.dumps(replacement),)).rowcount
                                if not inserted:
                                    return self.respond(409, {"error": "管理密码已设置，请登录"})
                                store.db.execute("INSERT INTO settings(key,value) VALUES ('admin_session_version',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(version),))
                                store.db.execute("INSERT INTO activity(action,detail) VALUES (?,?)", ('auth', '已设置管理密码'))
                            verified = replacement, version
                        elif not isinstance(saved, str) or ":" not in saved or not hmac.compare_digest(saved, password_hash(password, saved.split(":", 1)[0])):
                            return self.respond(401, {"error": "密码不正确"})
                except (OSError, sqlite3.Error):
                    return self.respond(500, {"error": "本地认证数据写入失败，请检查数据库状态"})
                with lock:
                    attempts.clear()
                return self.start_session(verified)
            session = self.current_session()
            if not session:
                return self.respond(401, {"error": "登录已过期，请重新登录"})
            if not hmac.compare_digest(self.headers.get("X-CSRF-Token", ""), session["csrf"]):
                return self.respond(403, {"error": "页面会话已失效，请刷新后重试"})
            if route == "/api/logout":
                with lock, WebStore(app.web_path) as store, store.db:
                    store.db.execute('DELETE FROM admin_sessions WHERE session_id=?', (session["id"],))
                return self.respond(200, {"authenticated": False}, "binding_session=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0")
            if route == "/api/password":
                try:
                    return self.change_password(payload, session)
                except ValueError as error:
                    return self.respond(400, {"error": str(error)})
                except (OSError, sqlite3.Error):
                    return self.respond(500, {"error": "本地认证数据写入失败，请检查数据库状态"})
            routes = {
                "/api/transfer-reviews/resolve": lambda: review_transfer(app, payload),
                "/api/source-links/status": lambda: source_link_status(app, payload),
                "/api/source-links/check": lambda: source_link_status(app, payload, check=True),
                "/api/resources": lambda: app.save_resource(payload),
                "/api/resources/refresh-owned": lambda: app.refresh_registration_owned(payload),
                "/api/resources/delete": lambda: app.delete_resource(payload),
                "/api/resources/analyze": lambda: analyze(payload.get('description'), payload.get('corrections')),
                "/api/resources/plan": lambda: app.resource_plan(payload),
                "/api/resources/link-task": lambda: link_resource_task(payload),
                "/api/migration-associations/confirm": lambda: app.migration_association_confirm(payload),
                "/api/resources/submit": lambda: app.resource_submit(payload),
                "/api/resources/track-existing": lambda: app.resource_track_existing(payload),
                "/api/resources/search": lambda: app.discover_resource('search', payload),
                "/api/resources/inspect": lambda: app.discover_resource('inspect', payload),
                "/api/resources/parse": lambda: app.discover_resource('parse', payload),
                "/api/resources/candidates/status": lambda: app.discovery_candidate_status(payload),
                "/api/resources/candidates/prefill": lambda: app.prefill_discovery_candidate(payload),
                '/api/auto-selection/configure': lambda: app.auto_selection.configure(payload),
                '/api/auto-selection/run': lambda: app.auto_selection_run(payload),
                '/api/auto-selection/retry': lambda: app.auto_selection_run({'retry_failed': True}),
                '/api/auto-selection/status': lambda: app.auto_selection.set_status(payload),
                '/api/auto-selection/prefill': lambda: app.auto_selection_prefill(payload),
                '/api/followups/register': lambda: app.followups.register(payload),
                '/api/followups/configure': lambda: app.followups.configure(payload),
                '/api/followups/rebind': lambda: app.followups.rebind(payload),
                '/api/followups/check': lambda: app.followups.check(
                    payload.get('id'), force_repair=payload.get('force_repair', False)),
                '/api/update-notifications/configure': lambda: app.update_notifications.configure(payload),
                '/api/update-notifications/process': lambda: app.update_notifications.process(),
                "/api/settings": lambda: app.save_settings(payload),
                '/api/xiaohongshu/login': lambda: app.xiaohongshu.request('open_login', payload),
                '/api/xiaohongshu/check': lambda: app.xiaohongshu.request('check', payload),
                "/api/resource-sources": lambda: app.save_sources(payload),
                "/api/resource-sources/check": lambda: app.check_resource_source(payload),
                "/api/groups": lambda: app._public_group(app.save_group(payload)),
                "/api/groups/delete": lambda: app.delete_group(payload.get("id")),
                "/api/delivery/enqueue": lambda: app.delivery_enqueue(payload),
                "/api/delivery/retry": lambda: app.delivery_retry(payload),
                "/api/delivery/reconcile": lambda: app.delivery_reconcile(payload),
                "/api/agent/token": app.pair_sender_agent,
                "/api/agent/start": app.start_sender_agent,
                "/api/delivery/claim": lambda: app.delivery_claim(payload),
                "/api/delivery/finish": lambda: app.delivery_finish(payload),
                "/api/preview": lambda: app.preview(payload),
                "/api/probe-cas": app.probe,
                "/api/connect": lambda: app.connect(payload),
                "/api/engine/refresh": app.refresh_engine,
                "/api/remote/link": lambda: app.remote_action('link', payload),
                "/api/remote/sync": lambda: app.remote_action('sync', payload),
                "/api/remote/retry-failed": lambda: app.remote_action('retry-failed', payload),
                "/api/remote/cancel": lambda: app.remote_action('cancel', payload),
                "/api/remote/directory": lambda: app.remote_action('directory', payload),
                "/api/remote/share": lambda: app.catalog_share(payload),
                "/api/inventory/statistics": lambda: app.catalog_statistics(payload),
                "/api/inventory/title": lambda: app.catalog_title(payload),
                "/api/inventory/share-preview": lambda: app.catalog_share_preview(payload),
                "/api/inventory/shares/refresh": lambda: app.catalog_share_refresh(payload),
                "/api/inventory/import": lambda: app.import_inventory(payload.get("folders")),
                "/api/match": lambda: app.match(payload),
                "/api/confirm-match": lambda: app.match(payload, confirm=True),
            }
            if route not in routes:
                return self.respond(404, {"error": "接口不存在"})
            try:
                self.respond(200, routes[route]())
            except DiscoveryError as error:
                self.respond(422 if error.blocked else 502, {'error': str(error), 'code': error.code, 'blocked': error.blocked})
            except (ValueError, TypeError, KeyError) as error:
                message = str(error) if isinstance(error, ValueError) else "请求字段格式不正确"
                self.respond(400, {"error": message})
            except CasError:
                self.respond(502, {"error": "连接测试失败，请检查转存服务地址、令牌和服务状态"})
            except (OSError, sqlite3.Error):
                self.respond(500, {"error": "本地数据写入失败，请检查目录权限和磁盘空间"})

    class BindingServer(ThreadingHTTPServer):
        def server_close(self):
            app.project_sender.close()
            app.registration_sync.stop()
            app.auto_selection.stop()
            app.update_notifications.stop()
            app.followups.stop()
            app.remote.stop()
            app.deliveries.close()
            super().server_close()

    server = BindingServer((host, port), Handler)
    server.daemon_threads = True
    server.app = app
    app.project_sender.attach(server.server_port)
    app.remote.start()
    app.registration_sync.start()
    app.followups.start()
    app.update_notifications.start()
    app.auto_selection.start()
    if app.engine:
        def connect_engine():
            try:
                app.probe()
            except (ValueError, CasError, OSError, sqlite3.Error):
                pass
        threading.Thread(target=connect_engine, daemon=True, name='binding-connect-engine').start()
    return server


def serve(host, port, data_dir):
    server = create_server(host, port, data_dir)
    print(f"Binding 网页后台：http://localhost:{server.server_port}（首次打开请设置管理密码）", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
