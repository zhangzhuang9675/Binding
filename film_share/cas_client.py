"""cloud-auto-save v0.8.18 boundary; HTTP success never means save success."""

import json
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class CasError(RuntimeError):
    """Remote request was rejected or a read could not be completed."""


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
            raise error_type(f"接口返回 HTTP {status}")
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

    def add_task(self, payload: dict) -> dict:
        if any(not payload.get(field) for field in ("taskname", "shareurl", "savepath")):
            raise ValueError("任务名、来源链接和保存路径不能为空")
        result = self._request("POST", "/api/add_task", payload)
        if result.get("success") is not True:
            raise UnknownOutcome("任务添加响应未确认成功，请核对后台")
        return result

    def run_tasks(self, tasks: list[dict]) -> str:
        if not tasks:
            raise ValueError("禁止空任务列表，避免运行全部远程任务")
        return self._request("POST", "/run_script_now", {"tasklist": tasks}, as_json=False)
