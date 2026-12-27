"""Authenticated same-origin gateway to the private bundled transfer engine."""
import hashlib
import http.client
import json
import re
from pathlib import Path
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit, urlunsplit

from .engine_run_store import classify_engine_error


_PRIVATE_KEY = re.compile(
    r'(?i)(token|cookie|password|passwd|secret|authorization|credential|refresh|access[_-]?key|api[_-]?key|webui|raw[_-]?task)'
)
_PRIVATE_VALUE = re.compile(
    r'(?i)(token|cookie|password|passwd|secret|authorization|pwd|access[_-]?code)\s*[:=]\s*([^\s,;&]+)'
)
_PRIVATE_QUERY_KEY = re.compile(
    r'(?i)(token|cookie|password|passwd|secret|authorization|credential|refresh|access[_-]?key|api[_-]?key|webui|raw[_-]?task|access[_-]?code)'
)
_SAFE_ACCOUNT_KEYS = {
    'name', 'drive_type', 'enabled', 'default', 'is_default',
    # These fields describe the read-only directory scope.  They contain no
    # credentials and are needed by Binding to restore the account form.
    'sync_root_fid', 'sync_root_path',
}

# ``run_script_now`` always emits ``[DONE]`` after the worker exits.  The
# worker can still report a source or transfer failure immediately before that
# sentinel, so a terminal SSE frame alone must not be recorded as success.
_STREAM_FAILURE = re.compile(
    r"(?:来源|分享)(?:链接|地址)?[^\r\n]{0,80}(?:失效|无效|过期|取消|不存在|失败|错误|异常|中断)"
    r"|(?:转存|任务|执行|目录)[^\r\n]{0,80}(?:失败|错误|异常|中断)"
    r"|(?:来源目录未能完整核对|来源目录未读完整|目标目录未核实|目标目录未能完整核对|目标目录未读完整|目标目录身份已变化|无法核对作品登记|登记任务的来源、账号、版本或目标目录已变化|作品、账号或保存目录已变化)"
    r"|(?:source|share|transfer|task)[^\r\n]{0,80}(?:invalid|expired|failed|error)"
    r"|❌",
    re.IGNORECASE,
)
_STREAM_DONE = re.compile(r'(?m)^data:\s*\[DONE\]\s*$')


def _public_string(value):
    # Share passcodes are part of the task's public source URL and are needed
    # by the legacy engine page to continue reading the source.  Drop sensitive
    # query keys and fragments while retaining ordinary public share params.
    try:
        parsed = urlsplit(value)
        if parsed.scheme in ('http', 'https') and parsed.hostname in {'pan.baidu.com', 'pan.quark.cn'}:
            query = [(key, item) for key, item in parse_qsl(parsed.query, keep_blank_values=True)
                     if not _PRIVATE_QUERY_KEY.search(key)]
            # Rebuild the authority from the verified provider hostname so an
            # unexpected ``user:password@`` prefix can never escape.
            netloc = parsed.hostname
            try:
                port = parsed.port
            except ValueError:
                port = None
            if port:
                netloc = f'{netloc}:{port}'
            return urlunsplit((parsed.scheme, netloc, parsed.path,
                               urlencode(query, doseq=True), ''))
    except ValueError:
        pass
    return _PRIVATE_VALUE.sub(lambda match: match.group(1) + '=[redacted]', str(value))


def _public_value(value):
    if isinstance(value, dict):
        return {key: _public_value(item) for key, item in value.items()
                if isinstance(key, str) and not _PRIVATE_KEY.search(key)}
    if isinstance(value, list):
        return [_public_value(item) for item in value]
    if isinstance(value, str):
        return _public_string(value)
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return None


def _public_engine_data(value):
    """Return the legacy /data shape without engine credentials or raw secrets."""
    if not isinstance(value, dict):
        return {}
    result = {}
    for key, item in value.items():
        if not isinstance(key, str) or _PRIVATE_KEY.search(key):
            continue
        if key == 'accounts':
            if isinstance(item, list):
                result[key] = [{account_key: _public_value(account.get(account_key))
                                for account_key in _SAFE_ACCOUNT_KEYS
                                if account_key in account and not _PRIVATE_KEY.search(account_key)}
                               for account in item if isinstance(account, dict)]
            continue
        if key == 'tasklist':
            if isinstance(item, list):
                result[key] = [_public_value(task) for task in item if isinstance(task, dict)]
            continue
        # Keep compatibility flags and plugin defaults, applying the same
        # recursive private-key filter to nested values.
        if key in {'multi_drive_support', 'version'}:
            result[key] = _public_value(item)
    return result


class EngineConnection:
    def __init__(self, filename):
        self.filename = Path(filename)
        try:
            data = json.loads(self.filename.read_text(encoding='utf-8'))
            base, token = data['base_url'], data['token']
            parsed = urlsplit(base)
            if parsed.scheme != 'http' or parsed.hostname != '127.0.0.1' or not parsed.port or parsed.path not in ('', '/') or parsed.username or parsed.password or parsed.query or parsed.fragment or not isinstance(token, str) or not token:
                raise ValueError
        except (OSError, ValueError, TypeError, KeyError):
            raise ValueError('内置转存引擎连接文件无效') from None
        self.base, self.token, self.port = base.rstrip('/'), token, parsed.port

    def open(self, method, target, body, content_type):
        parsed = urlsplit(target)
        prefix = '/api/engine' if parsed.path.startswith('/api/engine/') else '/transfer'
        if not parsed.path.startswith(prefix + '/') or parsed.scheme or parsed.netloc:
            raise ValueError('转存页面路径不正确')
        path = unquote(parsed.path[len(prefix):])
        if '%' in path or '\\' in path or '\x00' in path or any(p in ('.', '..') for p in path.split('/')) or '//' in path:
            raise ValueError('转存页面路径不正确')
        if path.startswith('/api/db/'):
            raise ValueError('内置模式不开放数据库控制台，请使用账号和任务配置页面')
        if path in ('/login', '/logout'):
            raise ValueError('请通过 Binding 管理登录会话')
        if method == 'POST' and path == '/update':
            try:
                data = json.loads(body)
                if not isinstance(data, dict):
                    raise ValueError
            except (ValueError, TypeError, UnicodeError):
                raise ValueError('转存配置必须是 JSON 对象') from None
            # Internal authentication belongs to the supervisor, not engine forms.
            for key in ('webui', 'api_token'):
                data.pop(key, None)
            body = json.dumps(data, ensure_ascii=False).encode()
        if method == 'POST' and path == '/run_script_now':
            try:
                data = json.loads(body or b'')
            except (ValueError, TypeError, UnicodeError):
                raise ValueError('转存任务必须是 JSON 对象') from None
            if not isinstance(data, dict) or not isinstance(data.get('tasklist'), list) or not data['tasklist']:
                raise ValueError('至少选择一个转存任务')
            if any(not isinstance(item, dict) for item in data['tasklist']):
                raise ValueError('转存任务格式不正确')
            body = json.dumps(data, ensure_ascii=False).encode()
        query = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True) if k != 'token']
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=60)
        try:
            target_path = quote(path, safe='/') + ('?' + urlencode(query) if query else '')
            connection.request(method, target_path, body=body,
                               headers={'Accept': '*/*', 'Accept-Encoding': 'identity', 'Content-Type': content_type or 'application/json',
                                        'Authorization': 'Bearer ' + self.token})
            return connection, connection.getresponse(), path
        except Exception:
            connection.close()
            raise

    def location(self, value):
        parsed = urlsplit(value)
        if parsed.netloc and (parsed.scheme != 'http' or parsed.hostname != '127.0.0.1' or parsed.port != self.port):
            raise ValueError('引擎返回了不受支持的跳转')
        if parsed.path in ('/login', '/logout'):
            raise ValueError('内置引擎认证失败，请重启容器')
        path = parsed.path
        if not path.startswith('/'):
            path = '/' + path
        query = urlencode([(k,v) for k,v in parse_qsl(parsed.query, keep_blank_values=True) if k != 'token'])
        return urlunsplit(('', '', '/transfer' + path, query, parsed.fragment))


def wrapped_html(raw, csrf):
    """Prefix the original UI's requests without changing its checked-in source."""
    source = raw.decode('utf-8')
    # The bundled engine is versioned and updated together with Binding.
    source = source.replace('this.checkNewVersion();', 'this.versionTips = this.version;')
    source = re.sub(r'\b(src|href|action)=(\x22|\x27)/(?!/)([^\x22\x27]*)\2',
                    lambda m: f'{m[1]}={m[2]}/transfer/{m[3]}{m[2]}', source)
    # The nonce/CSRF are Binding session values; the engine token is never embedded.
    bridge = """<base href="/transfer/">
<script>
(() => {
  const csrf = CSRF_VALUE;
  const map = (value) => {
    const url = new URL(value, document.baseURI);
    if (url.origin === location.origin && !url.pathname.startsWith('/transfer/')) url.pathname = '/transfer' + url.pathname;
    return url.href;
  };
  const open = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = function(method, url, ...rest) {
    this.bindingWrite = !['GET','HEAD','OPTIONS'].includes(String(method).toUpperCase());
    this.bindingLocal = new URL(map(url)).origin === location.origin;
    return open.call(this, method, map(url), ...rest);
  };
  const send = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.send = function(body) {
    if (this.bindingWrite && this.bindingLocal) this.setRequestHeader('X-CSRF-Token', csrf);
    if (this.bindingWrite && this.bindingLocal) this.addEventListener('load', () => {
      try {
        if (new URL(this.responseURL).pathname === '/transfer/update' && JSON.parse(this.responseText).success === true)
          window.parent.postMessage({type: 'binding-engine-updated'}, location.origin);
      } catch (_) {}
    });
    return send.call(this, body);
  };
  const fetchOriginal = window.fetch.bind(window);
  window.fetch = (input, options = {}) => {
    const request = new Request(input instanceof Request ? new Request(map(input.url), input) : map(input), options);
    if (new URL(request.url).origin === location.origin && !['GET','HEAD','OPTIONS'].includes(request.method)) request.headers.set('X-CSRF-Token', csrf);
    return fetchOriginal(request);
  };
  if (window.EventSource) {
    const Original = window.EventSource;
    window.EventSource = class extends Original { constructor(url, options) { super(map(url), options); } };
  }
  document.addEventListener('DOMContentLoaded', () => {
    document.querySelectorAll('a[href="/transfer/logout"]').forEach(el => el.remove());
  });
})();
</script>""".replace('CSRF_VALUE', json.dumps(csrf))
    # CSP permits only these inline scripts by hash; no unsafe-inline allowance.
    source = source.replace('<head>', '<head>' + bridge, 1)
    hashes = ["'sha256-" + __import__('base64').b64encode(hashlib.sha256(m.group(1).encode()).digest()).decode() + "'"
              for m in re.finditer(r'<script(?:\s[^>]*)?>([\s\S]*?)</script>', source, flags=re.I) if m.group(1).strip()]
    return source.encode('utf-8'), hashes


def proxy_request(handler, engine, session, body=None, on_update=None, run_store=None):
    if engine is None:
        return handler.respond(404, {'error': '当前使用外部转存服务，未启用内置引擎'})
    connection = None
    try:
        connection, response, path = engine.open(handler.command, handler.path, body, handler.headers.get('Content-Type'))
        run_id = None
        if run_store is not None and handler.command == 'POST' and path in ('/api/binding/admin/run', '/run_script_now'):
            try:
                payload = json.loads(body or b'{}')
                tasklist = payload.get('tasklist', []) if isinstance(payload, dict) else []
                task_count = len(tasklist) if isinstance(tasklist, list) else 0
                task_context = [item for item in tasklist if isinstance(item, dict)] if isinstance(tasklist, list) else []
                run_id = run_store.start(task_count=task_count, task_context=task_context)
            except (ValueError, TypeError, json.JSONDecodeError):
                run_id = None
        content_type = response.getheader('Content-Type', 'application/octet-stream')
        if content_type.startswith('text/event-stream'):
            # Task/log streams can be quiet for much longer than the header timeout.
            if response.fp is not None:
                response.fp.raw._sock.settimeout(None)
            handler.send_response(response.status)
            handler.send_header('Content-Type', content_type)
            handler.send_header('Cache-Control', 'no-store')
            handler.send_header('Connection', 'close')
            handler.send_header('X-Content-Type-Options', 'nosniff')
            if run_id is not None:
                handler.send_header('X-Binding-Run-ID', str(run_id))
            handler.end_headers()
            handler.close_connection = True
            completed = False
            stream_failure = ''
            stream_probe = ''
            try:
                while chunk := response.read1(8192):
                    if run_id is not None:
                        text = chunk.decode('utf-8', errors='replace')
                        run_store.append(run_id, text)
                        # ``read1`` is allowed to split an SSE line in the
                        # middle.  Keep a short tail so a failure phrase or
                        # terminal sentinel spanning two network chunks is
                        # still recognized without retaining the full output.
                        probe = stream_probe + text
                        if not stream_failure:
                            for line in probe.splitlines():
                                if line.startswith('data:'):
                                    candidate = line[5:].lstrip()[:240]
                                    if candidate != '[DONE]' and _STREAM_FAILURE.search(candidate):
                                        stream_failure = candidate
                                        break
                        completed = completed or bool(_STREAM_DONE.search(probe))
                        stream_probe = probe[-512:]
                        completed = completed or b'data: [DONE]' in chunk or b'data:[DONE]' in chunk
                    handler.wfile.write(chunk)
                    handler.wfile.flush()
            except (OSError, http.client.HTTPException):
                # Headers have already been sent: retain a valid SSE response.
                try:
                    handler.wfile.write(b'event: binding-error\ndata: {"error":"Engine stream interrupted; check task state before retrying"}\n\n')
                    handler.wfile.flush()
                except OSError:
                    pass
                if run_id is not None:
                    run_store.finish(run_id, 'unknown', '转存输出连接中断，请核对网盘和运行状态',
                                     phase='reconcile', error_code='output_interrupted',
                                     retryable=True,
                                     next_action='核对网盘和运行状态后再决定是否重试')
            else:
                if run_id is not None:
                    if completed and stream_failure:
                        classification = classify_engine_error(stream_failure)
                        run_store.finish(run_id, classification['status'],
                                         f'引擎报告转存失败：{stream_failure}',
                                         phase=classification['phase'],
                                         error_code=classification['error_code'],
                                         retryable=classification['retryable'],
                                         next_action=classification['next_action'])
                    else:
                        run_store.finish(run_id, 'success' if completed else 'unknown', '' if completed else '输出未收到结束确认，请核对运行状态',
                                         phase='execution' if completed else 'reconcile',
                                         error_code='' if completed else 'output_incomplete',
                                         retryable=not completed,
                                         next_action='' if completed else '核对网盘和运行状态后再决定是否重试')
            return
        if run_id is not None:
            # The run contract is an SSE stream. A JSON/HTML response means
            # the engine rejected the request or returned an incompatible
            # page; close the durable record immediately instead of waiting
            # for stale-run recovery to hide the original cause.
            run_store.finish(
                run_id,
                'failed' if response.status >= 400 else 'unknown',
                '引擎未返回转存输出流，请核对任务和引擎状态',
                phase='reconcile', error_code='engine_response_incomplete',
                retryable=response.status < 400,
                next_action='核对引擎状态后再决定是否重试',
            )
        raw = response.read()
        headers = {}
        script_hashes = []
        if content_type.startswith('text/html'):
            raw, script_hashes = wrapped_html(raw, session['csrf'])
        elif content_type.startswith('application/json') and path == '/data':
            data = json.loads(raw)
            if isinstance(data, dict) and isinstance(data.get('data'), dict):
                data['data'] = _public_engine_data(data['data'])
            raw = json.dumps(data, ensure_ascii=False).encode()
        elif handler.command == 'POST' and path in ('/update', '/api/binding/admin/config') and content_type.startswith('application/json'):
            data = json.loads(raw)
            if data.get('success') is True and on_update:
                on_update()
        if response.getheader('Location'):
            headers['Location'] = engine.location(response.getheader('Location'))
        handler.respond(response.status, raw, content_type=content_type, engine=True, script_hashes=script_hashes, extra_headers=headers)
    except ValueError:
        if 'run_id' in locals() and run_id is not None:
            try:
                run_store.finish(run_id, 'failed', '引擎响应格式不正确',
                                 phase='execution', error_code='engine_response_invalid',
                                 retryable=False, next_action='检查引擎请求和任务配置')
            except Exception:
                pass
        handler.respond(400, {'error': '转存页面路径或响应不正确，请刷新后重试'})
    except (OSError, http.client.HTTPException):
        if 'run_id' in locals() and run_id is not None:
            try:
                run_store.finish(run_id, 'unknown', '内置转存引擎暂不可用，请核对运行状态',
                                 phase='reconcile', error_code='engine_unavailable',
                                 retryable=True,
                                 next_action='确认引擎进程后再决定是否重试')
            except Exception:
                pass
        handler.respond(502, {'error': '内置转存引擎暂不可用，请查看容器状态'})
    finally:
        if connection:
            connection.close()
