"""Windows desktop sender for Binding's persistent delivery queue.

The agent never stores client passwords. QQ and Xiaohongshu remain logged in by
the user; channel drivers only operate the already-open local applications.
Selectors and window titles are local configuration because they vary by client
version and account layout.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import sqlite3
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from .sender_transport import (
    AgentInstanceLock,
    OutcomeConflict,
    OutcomeOutbox,
    SenderClient,
    SenderInstanceBusy,
    SenderTransportError,
    SenderLeaseLost,
    SenderTokenRejected,
    normalize_base_url,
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
    SELECTORS = ('group_selector', 'chat_header_selector', 'composer_selector', 'sent_message_selector')

    def __init__(self, config, *, before_send=None):
        self.config = config
        self.before_send = before_send
        self._playwright = None
        self._context = None
        self._owns_context = True

    def _open(self):
        endpoint = self.config.get('cdp_url')
        if endpoint:
            try:
                endpoint = normalize_base_url(endpoint)
            except ValueError:
                raise DriverNotConfigured('小红书 CDP 地址必须是本机 HTTP(S) 调试端口') from None
        if endpoint:
            profile = self.config.get('profile_dir')
            if not isinstance(profile, str) or not profile:
                raise DriverNotConfigured('小红书 CDP 连接缺少专用资料目录，已停止发送')
            from .xiaohongshu_browser import _profile_matches
            if not _profile_matches(profile, urlsplit(endpoint).port or 18781):
                raise DriverNotConfigured('小红书 CDP 资料目录与运行中的专用 Chrome 不匹配，已停止发送')
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as error:
            raise DriverNotConfigured("小红书浏览器驱动需要安装 playwright") from error
        self._playwright = sync_playwright().start()
        if endpoint:
            self._owns_context = False
            browser = self._playwright.chromium.connect_over_cdp(endpoint, timeout=10000)
            expected = urlsplit(self.config.get('url', 'https://www.xiaohongshu.com/'))
            page_url = self.config.get('page_url')
            candidates = [(context, page) for context in browser.contexts for page in context.pages
                          if (urlsplit(page.url).scheme, urlsplit(page.url).netloc) == (expected.scheme, expected.netloc)]
            pages = [(context, page) for context, page in candidates if not page_url or page.url == page_url]
            # The configured conversation URL can change after a normal
            # Xiaohongshu navigation while the dedicated profile remains the
            # only authenticated page. Reuse that unique same-origin page,
            # matching the read-only session probe, instead of reporting a
            # false sender outage. Ambiguous pages still fail closed.
            if page_url and not pages and len(candidates) == 1:
                pages = candidates
            if len(pages) != 1:
                raise DriverNotConfigured('现有浏览器中没有唯一匹配的小红书标签页，请打开目标页或配置 page_url')
            self._context, page = pages[0]
            return page
        self._owns_context = True
        profile = Path(self.config.get("profile_dir", Path.home() / "Binding" / "xhs-profile"))
        if profile.name != 'xhs-profile':
            raise DriverNotConfigured('小红书专用资料目录末级名称必须为 xhs-profile')
        profile.mkdir(parents=True, exist_ok=True)
        self._context = self._playwright.chromium.launch_persistent_context(str(profile), headless=False)
        page = self._context.pages[0] if self._context.pages else self._context.new_page()
        page.goto(self.config.get("url", "https://www.xiaohongshu.com/"), wait_until="domcontentloaded")
        return page

    def _close(self):
        try:
            if self._context and self._owns_context:
                self._context.close()
        except Exception:
            LOG.warning('小红书任务结束后未能关闭执行端专用浏览器')
        finally:
            try:
                if self._playwright:
                    # Stop our CDP connection without closing a borrowed user
                    # context, its tabs, or the Chrome/Edge process.
                    self._playwright.stop()
            except Exception:
                LOG.warning('小红书浏览器连接未能正常断开')
            self._context = self._playwright = None

    def _confirm_target(self, page, job, *, wait=False):
        """Confirm the visible conversation by its exact configured group name.

        Clicking a group in the XHS sidebar is asynchronous.  A subsequent
        message task can therefore observe the previous conversation for a
        short period, which made otherwise valid multi-group queues fail with
        a stale-header error.  Waiting is only enabled immediately after the
        navigation click.  Later checks remain single reads so a page change
        during composition is still treated as a safety failure.
        """
        timeout = int(self.config.get('selector_timeout_ms', 5000))
        name = job.get('target_name')
        if not isinstance(name, str) or not name.strip():
            raise DriverNotConfigured('小红书任务缺少目标群名称，已停止发送')
        header_locator = page.locator(self.config['chat_header_selector'])
        deadline = time.monotonic() + timeout / 1000 if wait else 0
        while True:
            header = header_locator.inner_text(timeout=timeout)
            if header.strip() == name.strip():
                return
            if not wait or time.monotonic() >= deadline:
                raise DriverNotConfigured('小红书当前会话与预设群名称不匹配，已停止发送')
            page.wait_for_timeout(100)

    def _open_chat_from_explore(self, page):
        """Recover the dedicated browser's default landing page only during send."""
        current = urlsplit(page.url)
        if (not self.config.get('cdp_url') or current.scheme != 'https'
                or current.netloc != 'www.xiaohongshu.com' or current.path != '/explore'
                or page.locator(self.config['composer_selector']).count()):
            return
        nav = page.locator('a.link-wrapper:is([href="/chat"], [href^="/chat?"]):visible')
        if (nav.count() != 1 or nav.inner_text().strip() != '消息'
                or not nav.evaluate("e => e.origin === location.origin && (!e.target || e.target === '_self')")):
            return
        timeout = int(self.config.get('selector_timeout_ms', 5000))
        nav.click(timeout=timeout)
        try:
            page.locator(self.config['group_selector']).first.wait_for(state='visible', timeout=timeout)
        except Exception:
            raise DriverNotConfigured('已打开小红书消息页，群列表未就绪，请核对专用浏览器') from None
        opened = urlsplit(page.url)
        if (opened.scheme, opened.netloc) != (current.scheme, current.netloc) or not (
                opened.path == '/chat' or opened.path.startswith('/chat/')):
            raise DriverNotConfigured('小红书消息页地址异常，已停止发送')

    def _select_target(self, page, job):
        """Select one exact group and wait until its header is visible.

        The queue owns one job per target.  Re-selecting by visible name for
        every job lets a single calibrated browser session process multiple
        groups while refusing ambiguous duplicate names.
        """
        name = job.get('target_name')
        if not isinstance(name, str) or not name.strip():
            raise DriverNotConfigured('小红书任务缺少目标群名称，已停止发送')
        groups = page.locator(self.config['group_selector'])
        if not groups.count():
            self._open_chat_from_explore(page)
        matches = [groups.nth(index) for index in range(groups.count())
                   if groups.nth(index).inner_text().strip() == name.strip()]
        if len(matches) != 1:
            raise DriverNotConfigured('小红书群列表中没有唯一匹配的预设群，已停止发送')
        matches[0].click(timeout=int(self.config.get('selector_timeout_ms', 5000)))
        self._confirm_target(page, job, wait=True)

    def _composer(self, page):
        composer = page.locator(self.config['composer_selector'])
        if composer.count() != 1 or not composer.is_visible() or not composer.is_editable():
            raise DriverNotConfigured('小红书输入框不唯一、不可见或不可编辑，已停止发送')
        return composer

    @staticmethod
    def _composer_text(composer):
        kind = composer.evaluate('(element) => ({tag: element.tagName, editable: element.isContentEditable})')
        if kind['tag'] in ('INPUT', 'TEXTAREA'):
            text = composer.input_value()
        elif kind['editable']:
            text = composer.inner_text()
        else:
            raise DriverNotConfigured('小红书输入区域不是受支持的可编辑文本框')
        return text.replace('\r\n', '\n').replace('\r', '\n')

    @staticmethod
    def _message_text(message):
        return message.replace('\r\n', '\n').replace('\r', '\n')

    @classmethod
    def _message_signature(cls, message):
        """Compare rendered message text without treating layout wraps as edits."""
        return ' '.join(cls._message_text(message).split())

    @classmethod
    def _echo_signatures(cls, message):
        # XHS can omit the first line break entirely in a sent bubble.
        # Keep all other word boundaries, including those inside links.
        text = cls._message_text(message)
        return {cls._message_signature(text), cls._message_signature(text.replace('\n', '', 1))}

    def diagnose(self, job):
        """Inspect an already-open CDP conversation without clicks or queue access."""
        result = {'ready': False, 'calibrated': bool(self.config.get('calibrated')), 'checks': {}, 'issues': []}
        checks, issues = result['checks'], result['issues']
        if not self.config.get('cdp_url'):
            issues.append('只读诊断需要本机 CDP 地址；不会启动其他浏览器或复用普通 Chrome 登录')
            return result
        if not self.config.get('calibrated'):
            issues.append('小红书发送端尚未完成本机校准；诊断不会把页面可见误报为可发送')
            return result
        if not all(self.config.get(key) for key in self.SELECTORS):
            issues.append('请先校准群列表、会话标题、输入框及本人消息回显选择器')
            return result
        stage = 'browser_connected'
        try:
            page = self._open()
            checks[stage] = True
            stage = 'group_unique'
            groups = page.locator(self.config['group_selector'])
            checks[stage] = sum(groups.nth(index).inner_text().strip() == job.get('target_name')
                                for index in range(groups.count())) == 1
            if not checks[stage]:
                issues.append('群列表中没有唯一匹配的预设群；诊断不会切换会话')
                return result
            stage = 'target_identity'
            self._confirm_target(page, job)
            checks[stage] = True
            stage = 'composer_editable'
            composer = self._composer(page)
            checks[stage] = True
            stage = 'draft_empty'
            checks[stage] = not self._composer_text(composer).strip()
            if not checks[stage]:
                issues.append('输入框已有草稿，已保留原文')
            stage = 'message_echo_sample'
            checks[stage] = page.locator(self.config['sent_message_selector']).count() > 0
            if not checks[stage]:
                issues.append('未找到本人消息回显样本，需要进一步校准')
            result['ready'] = all(checks.values())
        except DriverNotConfigured as error:
            checks[stage] = False
            issues.append(str(error))
        except Exception:
            checks[stage] = False
            issues.append('小红书连接或页面校验失败，请检查 CDP、目标页面及选择器；未发送消息')
        finally:
            self._close()
        return result

    def send(self, job):
        if not self.config.get("calibrated"):
            raise DriverNotConfigured("小红书群聊驱动待本机校准，任务未发送")
        if job.get('poster_path'):
            raise DriverNotConfigured('当前小红书执行端只支持文字，图片任务尚未发送')
        if not all(self.config.get(key) for key in self.SELECTORS):
            raise DriverNotConfigured('小红书群聊需要配置群列表、会话标题、输入框和消息回显选择器')
        triggered = False
        try:
            page = self._open()
            self._select_target(page, job)
            composer = self._composer(page)
            if self._composer_text(composer).strip():
                raise DriverNotConfigured("小红书输入框已有草稿，已停止避免覆盖")
            messages = page.locator(self.config["sent_message_selector"])
            expected_text = self._message_text(job['text'])
            expected_signatures = self._echo_signatures(expected_text)
            old_count = sum(self._message_signature(messages.nth(index).inner_text()) in expected_signatures
                            for index in range(messages.count()))
            composer.fill(expected_text)
            self._confirm_target(page, job)
            if self._composer_text(composer) != expected_text:
                raise DriverNotConfigured('小红书输入框未确认完整待发送正文，已停止发送')
            if self.before_send:
                self.before_send()
                self._confirm_target(page, job)
                if self._composer_text(composer) != expected_text:
                    raise DriverNotConfigured('小红书草稿在发送确认期间发生变化，已停止发送')
            triggered = True
            composer.press(self.config.get("send_key", "Enter"))
            deadline = time.monotonic() + int(self.config.get("send_wait_ms",3000))/1000
            while time.monotonic() < deadline:
                count = sum(self._message_signature(messages.nth(index).inner_text()) in expected_signatures
                            for index in range(messages.count()))
                if count > old_count and not self._composer_text(composer).strip():
                    self._confirm_target(page, job)
                    return
                page.wait_for_timeout(200)
            raise DeliveryUnknown("小红书已触发发送，但未能从页面确认新消息回显")
        except Exception as error:
            if triggered:
                raise DeliveryUnknown("小红书可能已发送，请核对群消息；执行端不会自动重发") from error
            raise
        finally:
            self._close()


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
    _atomic_json(path, _example_config(), exclusive=True)
    return path


def _example_config():
    return {
        "base_url": "http://127.0.0.1:18679",
        "token": "粘贴网页生成的一次性执行端令牌",
        "poll_seconds": 3,
        "qq": {
            "window_title_re": "^QQ$", "ocr_wait": 8, "send_wait": 8,
            "reference_size": [1200, 800],
            "bound_targets": [],
        },
        "xiaohongshu": {
            "calibrated": False,
            "profile_dir": str(Path.home() / "Binding" / "xhs-profile"),
            "bound_targets": [],
        },
    }


def _atomic_json(path, value, *, exclusive=False):
    """Publish complete UTF-8 JSON, preserving any prior file on failure."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f'.{path.name}.', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8', newline='\n') as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        if exclusive:
            # A same-volume hard link publishes atomically without replacing
            # another process' newly-created configuration.
            os.link(temporary, path)
        else:
            for attempt in range(5):
                try:
                    os.replace(temporary, path)
                    break
                except OSError as error:
                    # Windows readers and file scanners can briefly deny a
                    # rename after the previous status was published. Keep
                    # the complete old file until replacement succeeds.
                    if getattr(error, 'winerror', None) not in (5, 32, 33) or attempt == 4:
                        raise
                    time.sleep(0.05 * (attempt + 1))
    finally:
        Path(temporary).unlink(missing_ok=True)


def pair_local(path, data_dir="data"):
    """Pair with this local installation without printing the bearer token."""
    from .web_services import WebApp
    path = Path(path)
    if path.exists():
        raise ValueError("本地执行端配置已存在，保留现有配对；如需重新配对请先备份该文件")
    app = WebApp(data_dir)
    published = False
    try:
        config = _example_config()
        config["data_dir"] = str(Path(data_dir).resolve())
        config["qq_output_dir"] = str(path.resolve().parent / "qq-evidence")
        def persist(token):
            nonlocal published
            config['token'] = token
            _atomic_json(path, config, exclusive=True)
            published = True
        app.pair_sender_agent(persist=persist)
        return path
    except Exception:
        if published:
            path.unlink(missing_ok=True)
        raise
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


class _AgentHealth:
    """Keep a lease alive during slow desktop operations and publish local health."""
    def __init__(self, client, path, retry_delay=None):
        self.client, self.path = client, path
        self.retry_delay = retry_delay
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._worker = None
        self._lease_rejected = False
        self._status = {'instance_id': client.instance_id, 'pid': os.getpid(), 'state': 'idle',
                        'job_id': None, 'last_job_id': None, 'last_result': None}

    def update(self, state, job_id=None, result=None):
        with self._lock:
            self._status.update(state=state, job_id=job_id, updated_at=datetime.now(timezone.utc).isoformat(timespec='seconds'))
            if result:
                self._status.update(last_job_id=job_id, last_result=result)
            _atomic_json(self.path, self._status)

    def pulse(self):
        with self._lock:
            state, job_id = self._status['state'], self._status['job_id']
        try:
            self.client.heartbeat(state, job_id)
        except SenderLeaseLost:
            with self._lock:
                self._lease_rejected = True
            raise
        with self._lock:
            # Another thread may have started sending while the request was
            # in flight. Refresh the timestamp without reverting its state.
            self._status['updated_at'] = datetime.now(timezone.utc).isoformat(timespec='seconds')
            _atomic_json(self.path, self._status)

    def assert_lease(self):
        with self._lock:
            rejected = self._lease_rejected
        if rejected:
            raise SenderLeaseLost('执行端的配对或发送会话已被服务端拒绝，本次执行已停止')

    def authorize_send(self):
        self.assert_lease()
        self.pulse()
        self.assert_lease()

    def _keep_alive(self):
        while not self._stop.wait(15):
            try:
                self.pulse()
            except (SenderTransportError, OSError) as error:
                LOG.warning('执行端心跳暂未确认：%s', error)

    def __enter__(self):
        while True:
            try:
                self.pulse()  # Acquire the server lease before reporting or claiming.
                with self._lock:
                    # Startup may wait for an earlier owner's lease to expire;
                    # no desktop task has been claimed during that wait.
                    self._lease_rejected = False
                break
            except SenderTokenRejected:
                # The supervisor restarts us with the current pairing file.
                raise
            except (SenderTransportError, OSError) as error:
                try:
                    self.client.heartbeat('stopped')
                except (SenderTransportError, OSError):
                    pass
                if not isinstance(error, SenderTransportError) or self.retry_delay is None:
                    raise
                self.update('error')
                LOG.warning('等待本机 Binding 恢复连接：%s', error)
                time.sleep(self.retry_delay)
        self._worker = threading.Thread(target=self._keep_alive, daemon=True, name='binding-sender-heartbeat')
        self._worker.start()
        return self

    def __exit__(self, *_args):
        self._stop.set()
        if self._worker:
            self._worker.join(timeout=min(getattr(self.client, 'timeout', 20) + 1, 30))
        try:
            self.update('stopped')
            if not self._worker or not self._worker.is_alive():
                self.client.heartbeat('stopped')
            else:
                # An in-flight request must finish before releasing ownership;
                # leave its lease to expire rather than race an old heartbeat.
                LOG.warning('心跳请求尚未结束，服务端会话将在超时后释放')
        except (SenderTransportError, OSError) as error:
            LOG.warning('执行端停止状态暂未确认：%s', error)


@contextmanager
def _sender_health_session(config_path, client, status_path, retry_delay):
    with AgentInstanceLock() as desktop:
        marker = None
        if os.getenv("BINDING_PROJECT_SENDER") == "1":
            # Only this Windows user's desktop lock holder can have written
            # the marker. Once we hold the lock the previous worker has exited.
            marker = desktop.path.with_name("project-sender-lease.json")
            key = os.path.normcase(str(Path(config_path).resolve())) + "\0" + client.base_url
            project = hashlib.sha256(key.encode("utf-8")).hexdigest()
            try:
                previous = json.loads(marker.read_text(encoding="utf-8"))
                old_id = previous.get("instance_id") if isinstance(previous, dict) else None
                if (isinstance(old_id, str) and previous.get("project") == project
                        and str(uuid.UUID(old_id)) == old_id):
                    # This client has not started any heartbeat thread yet.
                    # Binding only releases the exact prior ID when it still owns the lease.
                    new_id = client.instance_id
                    client.instance_id = old_id
                    try:
                        client.heartbeat("stopped")
                    finally:
                        client.instance_id = new_id
            except (OSError, ValueError, SenderTransportError):
                pass
        with _AgentHealth(client, status_path, retry_delay) as health:
            if marker is not None:
                try:
                    _atomic_json(marker, {"project": project, "instance_id": client.instance_id})
                except OSError:
                    LOG.warning("无法记录本次执行端标识，项目重启后将等待旧心跳过期")
            yield health


def run(config_path, once=False, job_id=None):
    config = load_config(config_path)
    client = SenderClient(config["base_url"], config["token"], timeout=config.get("request_timeout", 20))
    client.instance_id = str(uuid.uuid4())
    delay = max(1, min(60, int(config.get("poll_seconds", 3))))
    # A targeted claim is intrinsically one-shot.  Treat it as such even when
    # callers omit --once, so a command cannot accidentally drain the queue.
    one_job = bool(once or job_id is not None)
    try:
        # All sender configurations on this Windows account share one lock;
        # they operate the same foreground QQ/Xiaohongshu desktop session.
        status_path = Path(config.get('status_path') or Path(config_path).resolve().with_name('sender-status.json'))
        if not status_path.is_absolute():
            status_path = Path(config_path).resolve().parent / status_path
        status_path = status_path.resolve()
        config_resolved = Path(config_path).resolve()
        outbox_path = _outbox_path(config_path, config).resolve()
        if status_path in (config_resolved, outbox_path):
            raise ValueError('执行端状态文件不能覆盖 sender.json 或结果记录文件')
        with _sender_health_session(config_path, client, status_path, None if one_job else delay) as health:
            outbox = OutcomeOutbox(outbox_path)
            from .qq_desktop import QQDesktopSender, QQDeliveryUnknown
            from .sender_channels import XiaohongshuMonitor
            channel_monitor = XiaohongshuMonitor(config_path, config, client)
            drivers = {
                "qq": QQDesktopSender(config.get("qq", {}), config.get("qq_output_dir", "data/sender"), before_send=health.authorize_send),
                "qq_channel": QQDesktopSender(config.get("qq", {}), config.get("qq_output_dir", "data/sender"), before_send=health.authorize_send),
                "xiaohongshu": XiaohongshuBrowserDriver(config.get("xiaohongshu", {}), before_send=health.authorize_send),
            }
            uncertain_errors = (DeliveryUnknown, QQDeliveryUnknown)
            LOG.info("Binding 执行端已启动：%s", client.base_url)
            while True:
                try:
                    # Recover every durable outcome before claiming anything.
                    # A failed report remains in the outbox, so no desktop
                    # operation can be repeated while Binding is unavailable.
                    health.assert_lease()
                    health.update('idle')
                    health.pulse()
                    recovered = outbox.pending()
                    outbox.flush(client)
                    if job_id is not None and any(result['id']==job_id for result in recovered):
                        return 0 if next(result['status'] for result in recovered if result['id']==job_id)=='sent' else 2
                    orphans = client.recover()
                    if orphans:
                        LOG.warning("已将 %s 条遗留发送中任务隔离为待核对，不会重发",len(orphans))
                    try:
                        # XHS login checks are auxiliary to the QQ desktop
                        # queue. A browser/CDP or report failure must not keep
                        # an otherwise usable QQ sender from polling work.
                        channel_monitor.tick()
                    except (SenderTransportError, OSError, ValueError) as error:
                        LOG.warning("小红书状态检查暂未完成，继续处理其他渠道：%s", error)
                    job = client.next_job(job_id)
                except SenderLeaseLost:
                    raise
                except SenderTransportError as error:
                    LOG.error("无法连接 Binding：%s", error)
                    health.update('error')
                    if one_job:
                        return 2
                    time.sleep(delay)
                    continue
                if job is None:
                    if one_job:
                        if job_id is not None:
                            LOG.error('指定任务未领取，任务可能不存在、未就绪或已被核对')
                            return 2
                        return 0
                    time.sleep(delay)
                    continue
                try:
                    health.update('sending', job['id'])
                    health.pulse()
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
                health.update('idle' if result['status'] == 'sent' else 'error', job['id'], result['status'])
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
    except (SenderInstanceBusy, SenderTransportError, OutcomeConflict, sqlite3.Error, OSError, ValueError) as error:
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
    parser.add_argument("--diagnose-xiaohongshu", action="store_true", help="只读检查现有小红书 CDP 页面，不领取任务或发送消息")
    parser.add_argument("--target-name", help="小红书只读诊断的准确群名")
    parser.add_argument("--target-identifier", help="已废弃，仅为兼容旧版诊断命令")
    parser.add_argument("--diagnostic-file", help="本机诊断结果 JSON 路径")
    parser.add_argument("--prepare-qq", action="store_true", help="重开 QQ 并启用控件读取")
    args = parser.parse_args(argv)
    if args.diagnose_xiaohongshu:
        if any((args.init, args.pair_local, args.verify_job, args.once, args.job_id, args.diagnose_qq, args.prepare_qq)):
            parser.error('小红书只读诊断不能与发送、配对或其他操作同时执行')
        if not args.target_name or not args.target_name.strip():
            parser.error('小红书只读诊断需要 --target-name')
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    path = _config_path(args.config)
    if args.diagnose_xiaohongshu:
        config = load_config(path)
        output = Path(args.diagnostic_file or 'data/sender/xiaohongshu-diagnostic.json').expanduser().resolve()
        config_resolved = path.expanduser().resolve()
        try:
            same_file = output.exists() and output.samefile(config_resolved)
        except OSError:
            same_file = False
        if same_file or output == config_resolved:
            raise ValueError('小红书诊断输出不能覆盖 sender.json 配置文件')
        xhs = config.get('xiaohongshu', {})
        if not isinstance(xhs, dict):
            raise ValueError('sender.json 中的 xiaohongshu 必须是配置对象')
        with AgentInstanceLock():
            result = XiaohongshuBrowserDriver(xhs).diagnose({
                'target_name': args.target_name.strip(), 'target_identifier': '',
            })
        _atomic_json(output, result)
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result['ready'] else 2
    if args.verify_job is not None:
        return verify_job(path,args.verify_job,args.data_dir)
    if args.pair_local:
        print(pair_local(path,args.data_dir or 'data'))
        return 0
    if args.diagnose_qq or args.prepare_qq:
        from .qq_desktop import diagnose, prepare_accessibility
        result = prepare_accessibility() if args.prepare_qq else diagnose()
        output = Path(args.diagnostic_file or 'data/sender/qq-diagnostic.json')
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
