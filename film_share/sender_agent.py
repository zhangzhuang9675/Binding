"""Windows desktop sender for Binding's persistent delivery queue.

The agent never stores client passwords. QQ and Xiaohongshu remain logged in by
the user; channel drivers only operate the already-open local applications.
Selectors and window titles are local configuration because they vary by client
version and account layout.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


LOG = logging.getLogger("binding.sender")


class DriverNotConfigured(RuntimeError):
    pass


class DeliveryUnknown(RuntimeError):
    pass


def _request(base_url: str, token: str, path: str, method="GET", payload=None):
    raw = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = Request(base_url.rstrip("/") + path, data=raw, method=method, headers={
        "Accept": "application/json", "Authorization": f"Bearer {token}",
        **({"Content-Type": "application/json"} if raw is not None else {}),
    })
    with urlopen(request, timeout=20) as response:
        return json.loads(response.read().decode("utf-8"))


class QQDesktopDriver:
    def __init__(self, config):
        self.config = config

    def send(self, job):
        if job.get("target_channel") == "qq_channel":
            raise DriverNotConfigured("QQ 频道/子频道 UI 导航尚未校准，任务未发送")
        try:
            from pywinauto import Desktop
        except ImportError as error:
            raise DriverNotConfigured("QQ 驱动需要安装 pywinauto") from error
        title = self.config.get("window_title", "QQ")
        windows = Desktop(backend="uia").windows(title_re=self.config.get("window_title_re", title))
        if not windows:
            raise DriverNotConfigured("没有找到已登录的 Windows QQ 窗口，请先打开 QQ")
        if not all(self.config.get(key) for key in ("search_control", "result_control", "chat_header_control", "composer_control")):
            raise DriverNotConfigured("QQ NT 需要配置搜索结果、会话标题和输入框控件")
        window = windows[0]
        window.set_focus()
        search = _child(window, self.config["search_control"])
        search.click_input()
        search.set_edit_text(job["target_identifier"])
        time.sleep(float(self.config.get("search_wait", 1)))
        result = _child(window, self.config["result_control"])
        result_text = result.window_text()
        if job["target_name"] not in result_text and job["target_identifier"] not in result_text:
            raise DriverNotConfigured("QQ 搜索结果与预设群名称或群号不匹配，已停止发送")
        result.click_input()
        time.sleep(float(self.config.get("open_wait", 1)))
        header = _child(window, self.config["chat_header_control"]).window_text()
        if job["target_name"] not in header:
            raise DriverNotConfigured("QQ 当前会话标题与预设群名称不匹配，已停止发送")
        composer = _child(window, self.config["composer_control"])
        composer.click_input()
        try:
            import pyperclip
            pyperclip.copy(job["text"])
            composer.type_keys("^v")
        except ImportError as error:
            raise DriverNotConfigured("QQ 中文消息粘贴需要安装 pyperclip") from error
        if self.config.get("send_key", "ENTER"):
            composer.type_keys("{" + self.config.get("send_key", "ENTER") + "}")
        time.sleep(float(self.config.get("send_wait", 1)))


class XiaohongshuBrowserDriver:
    def __init__(self, config):
        self.config = config
        self._playwright = None
        self._context = None

    def _open(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as error:
            raise DriverNotConfigured("小红书浏览器驱动需要安装 playwright") from error
        profile = Path(self.config.get("profile_dir", Path.home() / "Binding" / "xhs-profile"))
        profile.mkdir(parents=True, exist_ok=True)
        self._playwright = sync_playwright().start()
        self._context = self._playwright.chromium.launch_persistent_context(str(profile), headless=False)
        page = self._context.pages[0] if self._context.pages else self._context.new_page()
        page.goto(self.config.get("url", "https://www.xiaohongshu.com/"), wait_until="domcontentloaded")
        return page

    def send(self, job):
        page = self._open()
        try:
            if not all(self.config.get(key) for key in ("group_selector", "chat_header_selector", "composer_selector", "sent_message_selector")):
                raise DriverNotConfigured("小红书群聊需要配置群列表、会话标题、输入框和消息回显选择器")
            groups = page.locator(self.config["group_selector"]).filter(has_text=job["target_name"])
            if groups.count() != 1:
                raise DriverNotConfigured("小红书群列表中没有唯一匹配的预设群，已停止发送")
            group = groups.first
            group.click(timeout=int(self.config.get("selector_timeout_ms", 5000)))
            header = page.locator(self.config["chat_header_selector"]).inner_text(timeout=int(self.config.get("selector_timeout_ms", 5000)))
            if job["target_name"] not in header:
                raise DriverNotConfigured("小红书当前会话与预设群名称不匹配，已停止发送")
            composer = page.locator(self.config["composer_selector"]).first
            composer.fill(job["text"])
            composer.press(self.config.get("send_key", "Enter"))
            try:
                page.locator(self.config["sent_message_selector"]).filter(has_text=job["text"]).last.wait_for(state="visible", timeout=int(self.config.get("send_wait_ms", 3000)))
            except Exception as error:
                raise DeliveryUnknown("小红书已触发发送，但未能从页面确认消息回显") from error
        finally:
            if self._context:
                self._context.close()
            if self._playwright:
                self._playwright.stop()
                self._context = None
                self._playwright = None


def _child(window, spec):
    if not isinstance(spec, dict):
        raise DriverNotConfigured("QQ 控件定位必须是 JSON 对象")
    allowed = {key: value for key, value in spec.items() if key in {"title", "title_re", "control_type", "auto_id", "found_index"}}
    if not allowed:
        raise DriverNotConfigured("QQ 控件定位需要 title、title_re、control_type 或 auto_id")
    control = window.child_window(**allowed)
    if not control.exists(timeout=2):
        raise DriverNotConfigured(f"找不到 QQ 控件：{allowed}")
    return control


def _config_path(value=None):
    return Path(value or os.getenv("BINDING_SENDER_CONFIG", Path.home() / "Binding" / "sender.json"))


def load_config(path):
    try:
        config = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError(f"找不到执行端配置文件：{path}") from None
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise ValueError("执行端配置文件不是有效 JSON") from None
    if not isinstance(config, dict) or not isinstance(config.get("base_url"), str) or not config["base_url"].strip() or not isinstance(config.get("token"), str) or not config["token"].strip():
        raise ValueError("sender.json 必须包含 base_url 和 token")
    return config


def create_example(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raise ValueError(f"配置文件已存在：{path}")
    path.write_text(json.dumps({
        "base_url": "http://127.0.0.1:18679",
        "token": "粘贴网页生成的一次性执行端令牌",
        "poll_seconds": 3,
        "qq": {
            "window_title_re": "QQ.*",
            "search_control": {"control_type": "Edit", "found_index": 0},
            "result_control": {"control_type": "ListItem", "found_index": 0},
            "chat_header_control": {"control_type": "Text", "found_index": 0},
            "composer_control": {"control_type": "Edit", "found_index": 1},
        },
        "xiaohongshu": {
            "profile_dir": str(Path.home() / "Binding" / "xhs-profile"),
            "group_selector": "[data-testid='chat-list-item']",
            "chat_header_selector": "[data-testid='chat-header']",
            "composer_selector": "textarea",
            "sent_message_selector": "[data-testid='message-item']",
        },
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def run(config_path, once=False):
    config = load_config(config_path)
    base_url, token = config["base_url"], config["token"]
    drivers = {"qq": QQDesktopDriver(config.get("qq", {})), "qq_channel": QQDesktopDriver(config.get("qq", {})), "xiaohongshu": XiaohongshuBrowserDriver(config.get("xiaohongshu", {}))}
    delay = max(1, min(60, int(config.get("poll_seconds", 3))))
    LOG.info("Binding 执行端已启动：%s", base_url)
    while True:
        try:
            response = _request(base_url, token, "/api/agent/next")
            job = response.get("job")
            if job:
                driver = drivers.get(job.get("target_channel"))
                try:
                    if not driver:
                        raise DriverNotConfigured(f"没有配置渠道驱动：{job.get('target_channel')}")
                    driver.send(job)
                    result = {"id": job["id"], "status": "sent", "error": ""}
                except Exception as error:  # The queue must retain the precise local reason.
                    LOG.error("任务 %s 未发送：%s", job.get("id"), error)
                    status = "unknown" if isinstance(error, DeliveryUnknown) else "failed"
                    result = {"id": job["id"], "status": status, "error": str(error)[:2000]}
                _request(base_url, token, "/api/agent/finish", method="POST", payload=result)
            elif once:
                return 0
            else:
                time.sleep(delay)
        except (HTTPError, URLError, OSError, ValueError) as error:
            LOG.error("无法连接 Binding：%s", error)
            if once:
                return 2
            time.sleep(delay)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Binding Windows 桌面发送执行端")
    parser.add_argument("--config", help="sender.json 路径")
    parser.add_argument("--init", action="store_true", help="生成本机 sender.json 示例")
    parser.add_argument("--once", action="store_true", help="只领取一条任务，适合校准驱动")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    path = _config_path(args.config)
    if args.init:
        print(create_example(path))
        return 0
    return run(path, once=args.once)


if __name__ == "__main__":
    raise SystemExit(main())
