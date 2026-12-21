"""cloud-auto-save v0.8.18 boundary; HTTP success never means save success."""

import hashlib
import json
import re
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class CasError(RuntimeError):
    """Remote request was rejected or a read could not be completed."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class UnknownOutcome(CasError):
    """A write may have reached the server. Reconcile before resubmitting."""


class ExistingShareLookupUnsupported(CasError):
    """An older engine cannot guarantee that a share lookup will not create."""


# The legacy engine reports per-task failures in the output stream and still
# emits its normal ``[DONE]`` sentinel.  A complete stream therefore only
# proves that the process ended, not that every source was readable.  Keep the
# matcher deliberately narrow so ordinary filenames containing words such as
# "error" do not turn an otherwise valid run into a failure.
_RUN_FAILURE = re.compile(
    r"(?:来源|分享)(?:链接|地址)?[^\r\n]{0,80}(?:失效|无效|过期|取消|不存在|失败|错误|异常|中断)"
    r"|(?:转存|任务|执行|目录)[^\r\n]{0,80}(?:失败|错误|异常|中断)"
    r"|(?:source|share|transfer|task)[^\r\n]{0,80}(?:invalid|expired|failed|error)"
    r"|❌",
    re.IGNORECASE,
)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


class CasClient:
    def __init__(self, base_url: str, token: str, transport=None, *, auth_mode="auto"):
        parsed = urlsplit(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("CAS_BASE_URL 必须是没有凭据、查询参数的 HTTP(S) 地址")
        if not token:
            raise ValueError("需要配置 CAS_TOKEN")
        if auth_mode not in ("auto", "bearer", "query"):
            raise ValueError("CAS 认证模式必须是 auto、bearer 或 query")
        self.base_url = base_url.rstrip("/")
        self._token = token
        self._opener = build_opener(_NoRedirect())
        self._transport = transport or self._http
        self._bridge = None
        self._header_auth = None if auth_mode == "auto" else auth_mode == "bearer"

    def _http(self, method: str, path: str, body: dict | None) -> tuple[int, bytes]:
        if self._header_auth is None:
            # Only this read-only request negotiates authentication. A rejected
            # or uncertain write is never replayed with different credentials.
            status, raw = self._send_http("GET", "/api/binding/capabilities", None, header_auth=True)
            if status == 200:
                try:
                    result = json.loads(raw)
                except (ValueError, UnicodeError):
                    result = None
                data = result.get("data") if isinstance(result, dict) else None
                self._header_auth = bool(isinstance(data, dict) and result.get("success") is True
                                         and data.get("version") == 1 and data.get("bearer_auth") is True)
            elif status in (401, 403, 404, 405):
                # External v0.8.18 engines use cookie/query authentication and
                # may have no Binding capability endpoint at all.
                self._header_auth = False
            else:
                raise CasError(f"认证能力探测返回 HTTP {status}", status=status)
        return self._send_http(method, path, body, header_auth=self._header_auth)

    def _send_http(self, method, path, body, *, header_auth):
        url = self.base_url + path
        headers = {"Accept": "application/json"}
        if header_auth:
            headers["Authorization"] = "Bearer " + self._token
        else:
            separator = "&" if "?" in path else "?"
            url += separator + urlencode({"token": self._token})
        request = Request(url, method=method, headers=headers)
        if body is not None:
            request.data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            request.add_header("Content-Type", "application/json")
        try:
            with self._opener.open(request, timeout=30) as response:
                return response.status, response.read()
        except HTTPError as error:
            with error:
                return error.code, error.read()

    def _request(self, method: str, path: str, body: dict | None = None, *, as_json: bool = True):
        attempts = 2 if method == "GET" else 1
        for attempt in range(attempts):
            try:
                status, raw = self._transport(method, path, body)
                break
            except (URLError, OSError, TimeoutError, HTTPException):
                if attempt + 1 < attempts:
                    continue
                error_type = UnknownOutcome if method != "GET" else CasError
                raise error_type("接口连接中断；写入结果需核对" if method != "GET" else "接口连接失败") from None
        if status != 200:
            error_type = UnknownOutcome if method != "GET" and status >= 500 else CasError
            raise error_type(f"接口返回 HTTP {status}", status=status)
        if not as_json:
            try:
                rejection = json.loads(raw)
            except (ValueError, UnicodeError):
                rejection = None
            if isinstance(rejection, dict) and rejection.get("success") is False:
                raise CasError("接口明确拒绝运行请求，请检查登录状态")
            try:
                return raw.decode("utf-8")
            except UnicodeError:
                raise UnknownOutcome("运行响应编码异常，不能确认执行端已完成响应；请核对后台") from None
        try:
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise ValueError
        except (ValueError, UnicodeError):
            error_type = UnknownOutcome if method != "GET" else CasError
            raise error_type("接口返回格式异常，不能判断成功") from None
        if result.get("success") is False:
            raise CasError("接口明确拒绝请求；请在后台检查")
        return result

    def read_data(self) -> dict:
        response = self._request("GET", "/data")
        data = response.get("data")
        if response.get("success") is not True or not isinstance(data, dict):
            raise CasError("配置响应结构与 v0.8.18 不符")
        for key in ("accounts", "tasklist"):
            items = data.get(key)
            if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
                raise CasError("配置中的账号或任务结构异常")
        return data

    def list_directory(self, account: str, path: str) -> dict:
        if not account or not path:
            raise ValueError("需要账号引用和目录路径")
        query = urlencode({"account_name": account, "path": path})
        return self._request("GET", "/get_savepath_detail?" + query)

    def read_directory(self, account: str, drive: str, fid="0") -> dict:
        """Read normalized folders. Callers must validate the exact account first."""
        if not isinstance(account, str) or not account or drive not in ("baidu", "quark") or not isinstance(fid, str) or not fid:
            raise ValueError("需要有效的网盘、账号和目录标识")
        if self._bridge is None:
            try:
                capabilities = self._request("GET", "/api/binding/capabilities")
            except CasError as error:
                if error.status != 404:
                    raise
                self._bridge = False
            else:
                data = capabilities.get("data", {})
                self._bridge = capabilities.get("success") is True and isinstance(data, dict) and data.get("version") == 1 and data.get("full_baidu_pagination") is True
        endpoint = "/api/binding/directory" if self._bridge else "/get_savepath_detail"
        response = self._request("GET", endpoint + "?" + urlencode({"account_name": account, "fid": fid}))
        data = response.get("data")
        if response.get("success") is not True or not isinstance(data, dict) or data.get("drive_type") != drive or not isinstance(data.get("list"), list):
            raise CasError("目录响应或网盘类型不匹配")
        if self._bridge and (data.get("account_name") != account or type(data.get("complete")) is not bool):
            raise CasError("兼容入口未确认账号或目录完整性")
        folders = []
        latest_file_ms = None
        for row in data["list"]:
            if not isinstance(row, dict):
                raise CasError("目录条目格式异常")
            is_dir = row.get("dir")
            if type(is_dir) is not bool:
                if row.get("file_type") not in (0, 1):
                    raise CasError("目录条目类型异常")
                is_dir = row["file_type"] == 0
            if not is_dir:
                modified = row.get("updated_at")
                if type(modified) is int and modified > 0:
                    # The Baidu adapter exposes server_mtime in seconds.
                    # Quark's updated_at is already Unix milliseconds.
                    millis = modified * 1000 if drive == "baidu" else modified
                    if millis <= 253402300799999:
                        latest_file_ms = max(latest_file_ms or 0, millis)
                continue
            name, identifier = row.get("file_name"), row.get("fid")
            if not isinstance(name, str) or not name or name in (".", "..") or "/" in name or "\x00" in name or not isinstance(identifier, (str, int)) or isinstance(identifier, bool) or not str(identifier):
                raise CasError("文件夹名称或标识异常")
            folders.append({"fid": str(identifier), "name": name})
        complete = data["complete"] if self._bridge else not (drive == "baidu" and len(data["list"]) >= 200)
        return {"folders": folders, "complete": complete, "latest_file_ms": latest_file_ms}

    def add_task(self, payload: dict) -> dict:
        if any(not payload.get(field) for field in ("taskname", "shareurl", "savepath")):
            raise ValueError("任务名、来源链接和保存路径不能为空")
        result = self._request("POST", "/api/add_task", payload)
        if result.get("success") is not True:
            raise UnknownOutcome("任务添加响应未确认成功，请核对后台")
        return result

    def append_registration_tasks(self, snapshot, tasks):
        """Append against the same account and task versions used to prepare the registration."""
        path = '/api/binding/admin/config'
        try:
            state = self._request('GET', path)['data']
        except CasError as error:
            if error.status != 404:
                raise
            # Unbundled v0.8.18 only supports one append per request.
            for task in tasks:
                fresh = self.read_data()
                if (fresh['accounts'] != snapshot['accounts'] or any(
                        row.get('shareurl') == task['shareurl'] and row.get('savepath') == task['savepath']
                        for row in fresh['tasklist'])):
                    raise CasError('转存配置已变化，请重新保存登记')
                self.add_task(task)
            return
        # Read the raw account identities after acquiring the public revision.
        # The compare-and-swap below also covers edits made after this check.
        fresh = self.read_data()
        if fresh['accounts'] != snapshot['accounts'] or fresh['tasklist'] != snapshot['tasklist']:
            raise CasError('转存配置已变化，请重新保存登记')
        self._request('POST', path, {'revision': state['revision'],
                                    'patch': {'tasklist': state['config']['tasklist'] + tasks}})

    def restore_registration_source(self, expected, task):
        """Clear one verified engine pause, preserving manual schedules and current account identities."""
        from .followup import LEGACY_EMPTY_SOURCE, task_key
        if task.get('shareurl_ban') != LEGACY_EMPTY_SOURCE:
            raise ValueError('只能恢复已核实的历史空分享暂停')
        path = '/api/binding/admin/config'
        public = self._request('GET', path)['data']
        now = self.read_data()
        if now['accounts'] != expected['accounts'] or now['tasklist'] != expected['tasklist']:
            raise CasError('配置已变化，下次重新核对来源')
        key = task_key(task)
        rows = public['config']['tasklist']
        matches = [i for i, row in enumerate(rows) if row.get('_binding_task_key') == key]
        if len(matches) != 1:
            raise CasError('待恢复的任务已变化')
        restored = list(rows)
        restored[matches[0]] = {k: v for k, v in rows[matches[0]].items() if k != 'shareurl_ban'}
        self._request('POST', path, {'revision': public['revision'], 'patch': {'tasklist': restored}})

    def followup_capabilities(self):
        try:
            response = self._request('GET', '/api/binding/capabilities')
        except CasError as error:
            if error.status == 404:
                return False
            raise
        return response.get('success') is True and response.get('data', {}).get('followup_management') is True

    def operations_state(self):
        """Read the engine's authenticated scheduler snapshot.

        The Binding bridge owns the scheduler object and returns only a
        sanitized summary.  This method intentionally does not fall back to
        ``/data`` or infer liveness from cron configuration.
        """
        response = self._request('GET', '/api/binding/admin/operations')
        data = response.get('data') if isinstance(response, dict) else None
        if response.get('success') is not True or not isinstance(data, dict):
            raise CasError('引擎运行状态响应不完整')
        return data

    def _followup_data(self, method, path, body=None):
        response = self._request(method, '/api/binding/followup/' + path, body)
        if response.get('success') is not True or not isinstance(response.get('data'), dict):
            raise CasError('追更接口没有确认有效结果')
        return response['data']

    def registration_snapshot(self, account, path):
        query = urlencode({'account_name': account, 'savepath': path, 'registration': '1'})
        return self._followup_data('GET', 'snapshot?' + query)

    def followup_snapshot(self, account, path):
        return self._followup_data('GET', 'snapshot?' + urlencode({'account_name': account, 'savepath': path}))

    def own_share(self, account, path, *, provided_url='', require_permanent=False, expected_folder_id='',
                  existing_only=False, include_files=False):
        if type(include_files) is not bool or (include_files and require_permanent is not True):
            raise ValueError('通知文件核对需要指定永久分享模式')
        if type(existing_only) is not bool or (existing_only and require_permanent is not True):
            raise ValueError('只读分享查询需要明确指定永久分享模式')
        # Capability probing is read-only. Never replay an owned-share creation
        # under a different authentication mode or on an unsupported engine.
        response = self._request('GET', '/api/binding/capabilities')
        if (response.get('success') is not True or not isinstance(response.get('data'), dict)
                or response['data'].get('owned_shares') is not True):
            if existing_only:
                raise ExistingShareLookupUnsupported('当前转存引擎不支持只读查询已有分享，请更新一体化部署')
            raise CasError('当前转存引擎不支持自有分享验证，请使用新版一体化部署')
        if existing_only and response['data'].get('existing_share_lookup') is not True:
            raise ExistingShareLookupUnsupported('当前转存引擎不支持只读查询已有分享，请更新一体化部署')
        if include_files and response['data'].get('permanent_share_files') is not True:
            raise CasError('当前转存引擎不支持永久分享文件核对，请更新一体化部署')
        body = {'account_name': account, 'savepath': path, 'share_url': provided_url}
        if require_permanent:
            body.update(require_permanent=True, expected_folder_id=expected_folder_id)
        if existing_only:
            body['existing_only'] = True
        if include_files:
            body['include_files'] = True
        try:
            response = self._request('POST', '/api/binding/owned-share', body)
        except UnknownOutcome:
            if existing_only:
                raise CasError('已有分享只读查询未完成，本次未创建新分享') from None
            raise
        if response.get('success') is not True or not isinstance(response.get('data'), dict):
            if existing_only:
                raise CasError('已有分享只读查询结果不完整，本次未创建新分享')
            raise UnknownOutcome('自有分享响应不完整，请核对结果；不会重复创建')
        return response['data']

    def followup_source(self, account, url):
        return self._followup_data('POST', 'source', {'account_name': account, 'shareurl': url})

    def source_link_status(self, account, url):
        return self._followup_data('POST', 'source-status', {'account_name': account, 'shareurl': url})

    def registration_source(self, account, url):
        """Read file and description evidence for the exact registered share URL."""
        return self._followup_data('POST', 'registration-source', {'account_name': account, 'shareurl': url})

    def read_share_statistics(self, account, folders):
        """Read provider counters through a boundary that never creates shares."""
        response = self._request('GET', '/api/binding/capabilities')
        if (response.get('success') is not True or not isinstance(response.get('data'), dict)
                or response['data'].get('share_statistics') is not True):
            raise CasError('当前转存引擎暂不支持分享统计，请更新一体化部署')
        response = self._request('POST', '/api/binding/share-statistics', {
            'account_name': account, 'folders': folders})
        if response.get('success') is not True or not isinstance(response.get('data'), dict):
            raise CasError('网盘统计接口没有返回可确认的数据')
        return response['data']

    def followup_mutate(self, expected, action, replacement=None):
        body = {'expected': expected, 'action': action}
        if replacement is not None:
            body['replacement'] = replacement
        return self._followup_data('POST', 'task', body)

    def retire_registration_tasks(self, snapshot, indices):
        return self._registration_batch(snapshot, indices, 'retire_registration')

    def relocate_registration_tasks(self, snapshot, indices, path, uids):
        return self._registration_batch(snapshot, indices, 'relocate_registration', path=path, uids=uids)

    def _registration_batch(self, snapshot, indices, action, **fields):
        state = json.dumps([snapshot['accounts'], snapshot['tasklist']], ensure_ascii=False,
                           sort_keys=True, separators=(',', ':'), allow_nan=False)
        return self._followup_data('POST', 'task', {'action': action, **fields,
            'snapshot': hashlib.sha256(state.encode()).hexdigest(), 'indices': indices})

    def run_tasks(self, tasks: list[dict]) -> str:
        if not tasks:
            raise ValueError("禁止空任务列表，避免运行全部远程任务")
        output = self._request("POST", "/run_script_now", {"tasklist": tasks}, as_json=False)
        # v0.8.18 wraps each process-output line in a data event and ends with
        # a separate, blank-line-terminated `data: [DONE]` event. This is only
        # an engine acknowledgment; it does not prove that drive files saved.
        stream = output.replace("\r\n", "\n").replace("\r", "\n")
        events = []
        if stream.endswith("\n\n"):
            for frame in stream.split("\n\n"):
                # Upstream adds two newlines even when readline already
                # returned one, so an additional empty line is normal.
                frame = frame.strip("\n")
                if not frame:
                    continue
                lines = frame.split("\n")
                if any(not line.startswith("data:") for line in lines):
                    break
                events.append("\n".join(line[5:].removeprefix(" ") for line in lines))
            else:
                if events and events[-1] == "[DONE]" and "[DONE]" not in events[:-1]:
                    failures = [event.strip() for event in events[:-1]
                                if _RUN_FAILURE.search(event)]
                    if failures:
                        # Preserve a short, operator-readable reason.  The
                        # transfer workflow records this as failed and the
                        # durable run projection exposes it on the next page
                        # load.  Do not treat a failed process as an unknown
                        # outcome because the engine did send a terminal ACK.
                        reason = failures[-1][:240]
                        raise CasError(f"引擎报告转存失败：{reason}")
                    return output
        raise UnknownOutcome("运行响应缺少完整 SSE 结束确认，请核对后台；不会自动重试")
