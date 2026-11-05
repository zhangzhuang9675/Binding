"""cloud-auto-save v0.8.18 boundary; HTTP success never means save success."""

import json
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


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


class CasClient:
    def __init__(self, base_url: str, token: str, transport=None):
        parsed = urlsplit(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("CAS_BASE_URL 必须是没有凭据、查询参数的 HTTP(S) 地址")
        if not token:
            raise ValueError("需要配置 CAS_TOKEN")
        self.base_url = base_url.rstrip("/")
        self._token = token
        self._opener = build_opener(_NoRedirect())
        self._transport = transport or self._http
        self._bridge = None

    def _http(self, method: str, path: str, body: dict | None) -> tuple[int, bytes]:
        separator = "&" if "?" in path else "?"
        url = self.base_url + path + separator + urlencode({"token": self._token})
        request = Request(url, method=method, headers={"Accept": "application/json"})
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
            return raw.decode("utf-8", errors="replace")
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
        for row in data["list"]:
            if not isinstance(row, dict):
                raise CasError("目录条目格式异常")
            is_dir = row.get("dir")
            if type(is_dir) is not bool:
                if row.get("file_type") not in (0, 1):
                    raise CasError("目录条目类型异常")
                is_dir = row["file_type"] == 0
            if not is_dir:
                continue
            name, identifier = row.get("file_name"), row.get("fid")
            if not isinstance(name, str) or not name or name in (".", "..") or "/" in name or "\x00" in name or not isinstance(identifier, (str, int)) or isinstance(identifier, bool) or not str(identifier):
                raise CasError("文件夹名称或标识异常")
            folders.append({"fid": str(identifier), "name": name})
        complete = data["complete"] if self._bridge else not (drive == "baidu" and len(data["list"]) >= 200)
        return {"folders": folders, "complete": complete}

    def add_task(self, payload: dict) -> dict:
        if any(not payload.get(field) for field in ("taskname", "shareurl", "savepath")):
            raise ValueError("任务名、来源链接和保存路径不能为空")
        result = self._request("POST", "/api/add_task", payload)
        if result.get("success") is not True:
            raise UnknownOutcome("任务添加响应未确认成功，请核对后台")
        return result

    def followup_capabilities(self):
        try:
            response = self._request('GET', '/api/binding/capabilities')
        except CasError as error:
            if error.status == 404:
                return False
            raise
        return response.get('success') is True and response.get('data', {}).get('followup_management') is True

    def _followup_data(self, method, path, body=None):
        response = self._request(method, '/api/binding/followup/' + path, body)
        if response.get('success') is not True or not isinstance(response.get('data'), dict):
            raise CasError('追更接口没有确认有效结果')
        return response['data']

    def followup_snapshot(self, account, path):
        return self._followup_data('GET', 'snapshot?' + urlencode({'account_name': account, 'savepath': path}))

    def followup_source(self, account, url):
        return self._followup_data('POST', 'source', {'account_name': account, 'shareurl': url})

    def followup_mutate(self, expected, action, replacement=None):
        body = {'expected': expected, 'action': action}
        if replacement is not None:
            body['replacement'] = replacement
        return self._followup_data('POST', 'task', body)

    def run_tasks(self, tasks: list[dict]) -> str:
        if not tasks:
            raise ValueError("禁止空任务列表，避免运行全部远程任务")
        return self._request("POST", "/run_script_now", {"tasklist": tasks}, as_json=False)
