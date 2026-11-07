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

from .sender_transport import (
    AgentInstanceLock,
    OutcomeConflict,
    OutcomeOutbox,
    SenderClient,
    SenderInstanceBusy,
    SenderTransportError,
)


LOG = logging.getLogger("binding.sender")


def _positive_job_id(value):
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError("任务 ID 必须是正整数") from None
    if parsed < 1:
        raise argparse.ArgumentTypeError("任务 ID 必须是正整数")
    return parsed


class DriverNotConfigured(RuntimeError):
    pass


class DeliveryUnknown(RuntimeError):
    pass


class QQDesktopDriver:
    """Compatibility entry point; all QQ text sends use the OCR driver."""
    def __init__(self, config):
        from .qq_desktop import QQDesktopSender
        self.driver = QQDesktopSender(config)

    def send(self, job):
        return self.driver.send(job)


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
        if not self.config.get("calibrated"):
            raise DriverNotConfigured("小红书群聊驱动待本机校准，任务未发送")
        triggered = False
        try:
            page = self._open()
            if not all(self.config.get(key) for key in ("group_selector", "chat_header_selector", "composer_selector", "sent_message_selector")):
                raise DriverNotConfigured("小红书群聊需要配置群列表、会话标题、输入框和消息回显选择器")
            groups = page.locator(self.config["group_selector"])
            matches = [groups.nth(index) for index in range(groups.count()) if groups.nth(index).inner_text().strip() == job["target_name"]]
            if len(matches) != 1:
                raise DriverNotConfigured("小红书群列表中没有唯一匹配的预设群，已停止发送")
            group = matches[0]
            group.click(timeout=int(self.config.get("selector_timeout_ms", 5000)))
            header = page.locator(self.config["chat_header_selector"]).inner_text(timeout=int(self.config.get("selector_timeout_ms", 5000)))
            if job["target_name"] != header.strip():
                raise DriverNotConfigured("小红书当前会话与预设群名称不匹配，已停止发送")
            composer = page.locator(self.config["composer_selector"]).first
            if composer.input_value().strip():
                raise DriverNotConfigured("小红书输入框已有草稿，已停止避免覆盖")
            messages = page.locator(self.config["sent_message_selector"])
            old_count = sum(messages.nth(index).inner_text().strip() == job['text'] for index in range(messages.count()))
            composer.fill(job["text"])
            triggered = True
            composer.press(self.config.get("send_key", "Enter"))
            deadline = time.monotonic() + int(self.config.get("send_wait_ms",3000))/1000
            while time.monotonic() < deadline:
                count = sum(messages.nth(index).inner_text().strip() == job['text'] for index in range(messages.count()))
                if count > old_count and not composer.input_value().strip():
                    return
                page.wait_for_timeout(200)
            raise DeliveryUnknown("小红书已触发发送，但未能从页面确认新消息回显")
        except Exception as error:
            if triggered:
                raise DeliveryUnknown("小红书可能已发送，请核对群消息；执行端不会自动重发") from error
            raise
        finally:
            if self._context:
                self._context.close()
            if self._playwright:
                self._playwright.stop()
                self._context = None
                self._playwright = None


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
            "window_title_re": "^QQ$", "ocr_wait": 8, "send_wait": 8,
        },
        "xiaohongshu": {
            "calibrated": False,
            "profile_dir": str(Path.home() / "Binding" / "xhs-profile"),
        },
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def pair_local(path, data_dir="data"):
    """Pair with this local installation without printing the bearer token."""
    from .web_services import WebApp
    path = Path(path)
    if path.exists():
        raise ValueError("本地执行端配置已存在，保留现有配对；如需重新配对请先备份该文件")
    app = WebApp(data_dir)
    try:
        create_example(path)
        config = json.loads(path.read_text(encoding="utf-8"))
        config["token"] = app.pair_sender_agent()["token"]
        config["data_dir"] = str(Path(data_dir).resolve())
        config["qq_output_dir"] = str(path.resolve().parent / "qq-evidence")
        path.write_text(json.dumps(config,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
        return path
    finally:
        app.deliveries.close()


def verify_job(config_path, job_id, data_dir=None):
    """Read-only QQ verification; never claims a task or triggers sending."""
    from .web_services import WebApp
    from .web_store import WebStore
    from .qq_desktop import QQDesktopSender
    config = load_config(config_path)
    with AgentInstanceLock():
        app = WebApp(data_dir or config.get("data_dir", "data"))
        try:
            if not app.sender_agent_authorized(config['token']):
                raise ValueError("本机执行端配对不匹配，不能核验此数据目录")
            job = app.deliveries.get(job_id)
            if job['status'] != 'unknown' or job['target_channel'] != 'qq':
                raise ValueError("只读核验仅适用于 QQ 群的待核对任务")
            QQDesktopSender(config.get('qq',{}),config.get('qq_output_dir','data/sender')).verify(job)
            app.deliveries.confirm_sent(job_id)
            with WebStore(app.web_path) as store:
                store.event('delivery',f"任务 {job_id} 已通过 QQ 只读核验确认为已发送（未重发）")
            LOG.info("任务 %s 已通过只读核验，未重新发送",job_id)
            return 0
        finally:
            app.deliveries.close()


def _outbox_path(config_path, config):
    value = config.get("outbox_path")
    if value:
        path = Path(value)
        if not path.is_absolute():
            path = Path(config_path).resolve().parent / path
        return path
    return Path(config_path).resolve().with_name("sender-outcomes.sqlite3")


def run(config_path, once=False, job_id=None):
    config = load_config(config_path)
    client = SenderClient(config["base_url"], config["token"], timeout=config.get("request_timeout", 20))
    delay = max(1, min(60, int(config.get("poll_seconds", 3))))
    # A targeted claim is intrinsically one-shot.  Treat it as such even when
    # callers omit --once, so a command cannot accidentally drain the queue.
    one_job = bool(once or job_id is not None)
    try:
        # All sender configurations on this Windows account share one lock;
        # they operate the same foreground QQ/Xiaohongshu desktop session.
        with AgentInstanceLock():
            outbox = OutcomeOutbox(_outbox_path(config_path, config))
            from .qq_desktop import QQDesktopSender, QQDeliveryUnknown
            drivers = {
                "qq": QQDesktopSender(config.get("qq", {}), config.get("qq_output_dir", "data/sender")),
                "qq_channel": QQDesktopSender(config.get("qq", {}), config.get("qq_output_dir", "data/sender")),
                "xiaohongshu": XiaohongshuBrowserDriver(config.get("xiaohongshu", {})),
            }
            uncertain_errors = (DeliveryUnknown, QQDeliveryUnknown)
            LOG.info("Binding 执行端已启动：%s", client.base_url)
            while True:
                try:
                    # Recover every durable outcome before claiming anything.
                    # A failed report remains in the outbox, so no desktop
                    # operation can be repeated while Binding is unavailable.
                    recovered = outbox.pending()
                    outbox.flush(client)
                    if job_id is not None and any(result['id']==job_id for result in recovered):
                        return 0 if next(result['status'] for result in recovered if result['id']==job_id)=='sent' else 2
                    orphans = client.recover()
                    if orphans:
                        LOG.warning("已将 %s 条遗留发送中任务隔离为待核对，不会重发",len(orphans))
                    job = client.next_job(job_id)
                except SenderTransportError as error:
                    LOG.error("无法连接 Binding：%s", error)
                    if one_job:
                        return 2
                    time.sleep(delay)
                    continue
                if job is None:
                    if one_job:
                        return 0
                    time.sleep(delay)
                    continue
                try:
                    outbox.begin(job["id"])
                except OutcomeConflict as error:
                    # The prior attempt has a durable result which could not
                    # be acknowledged.  Stopping is safer than sending twice.
                    LOG.error("任务 %s 已有待核对执行记录：%s", job.get("id"), error)
                    return 2
                driver = drivers.get(job.get("target_channel"))
                try:
                    if not driver:
                        raise DriverNotConfigured(f"没有配置渠道驱动：{job.get('target_channel')}")
                    driver.send(job)
                    result = {"id": job["id"], "status": "sent", "error": ""}
                except Exception as error:  # The queue must retain the precise local reason.
                    LOG.error("任务 %s 未发送：%s", job.get("id"), error)
                    status = "unknown" if isinstance(error, uncertain_errors) else "failed"
                    result = {"id": job["id"], "status": status, "error": str(error)[:2000]}
                # Persist before any network call.  If this process exits after
                # the desktop gesture, the next run reports unknown and never
                # invokes the driver for this same job again.
                try:
                    outbox.save(result)
                    outbox.flush(client)
                except SenderTransportError as error:
                    LOG.error("任务 %s 的发送结果暂未确认：%s", job.get("id"), error)
                    if one_job:
                        return 2
                    time.sleep(delay)
                    continue
                except (OutcomeConflict, OSError) as error:
                    LOG.error("任务 %s 的发送结果暂未确认：%s", job.get("id"), error)
                    return 2
                if one_job:
                    return 0 if result["status"] == "sent" else 2
                # Continue with the next job only after this result has been
                # durably acknowledged by Binding.
    except SenderInstanceBusy as error:
        LOG.error("无法启动发送执行端：%s", error)
        return 2


def main(argv=None):
    parser = argparse.ArgumentParser(description="Binding Windows 桌面发送执行端")
    parser.add_argument("--config", help="sender.json 路径")
    parser.add_argument("--init", action="store_true", help="生成本机 sender.json 示例")
    parser.add_argument("--pair-local", action="store_true", help="与本地数据目录配对并保存配置，不输出令牌")
    parser.add_argument("--data-dir", help="本地 Binding 数据目录")
    parser.add_argument("--verify-job", type=_positive_job_id, help="只核验已发送的待核对 QQ 任务，不重发")
    parser.add_argument("--once", action="store_true", help="只领取一条任务，适合校准驱动")
    parser.add_argument("--job-id", type=_positive_job_id, help="只领取指定的正整数任务，并在完成后退出")
    parser.add_argument("--diagnose-qq", action="store_true", help="仅检查 QQ 控件，不发送消息")
    parser.add_argument("--diagnostic-file", default="data/sender/qq-diagnostic.json")
    parser.add_argument("--prepare-qq", action="store_true", help="重开 QQ 并启用控件读取")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    path = _config_path(args.config)
    if args.verify_job is not None:
        return verify_job(path,args.verify_job,args.data_dir)
    if args.pair_local:
        print(pair_local(path,args.data_dir or 'data'))
        return 0
    if args.diagnose_qq or args.prepare_qq:
        from .qq_desktop import diagnose, prepare_accessibility
        result = prepare_accessibility() if args.prepare_qq else diagnose()
        output = Path(args.diagnostic_file)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"control_count": result["control_count"], "control_types": result["control_types"], "diagnostic_file": str(output.resolve())}, ensure_ascii=False))
        return 0
    if args.init:
        print(create_example(path))
        return 0
    return run(path, once=args.once, job_id=args.job_id)


if __name__ == "__main__":
    raise SystemExit(main())
