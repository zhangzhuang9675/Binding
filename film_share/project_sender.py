"""Own the paired Windows desktop sender for the lifetime of one web server."""
import os
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path
from urllib.parse import urlsplit

from .engine_runtime import ProcessJob
from .sender_agent import load_config
from .sender_transport import AgentInstanceLock, SenderInstanceBusy, normalize_base_url


class ProjectSender:
    def __init__(self, config_path, authorized, health):
        self.config_path = Path(config_path).resolve()
        self.authorized = authorized
        self.health = health
        self.windows = sys.platform == "win32"
        self.port = None
        self.lock = threading.Lock()
        self.stopping = threading.Event()
        self.monitor = None
        self.job = None
        self.child = None

    def attach(self, port):
        self.port = port
        if os.environ.get("BINDING_SENDER_CONFIG"):
            self.config_path = Path(os.environ["BINDING_SENDER_CONFIG"]).expanduser().resolve()
        if self.windows and os.getenv("BINDING_SENDER_AUTOSTART", "1") != "0":
            self.monitor = threading.Thread(target=self._watch, name="binding-project-sender", daemon=True)
            self.monitor.start()

    def validate_address(self, base_url):
        endpoint = urlsplit(normalize_base_url(base_url))
        if self.port is not None and (endpoint.scheme != "http" or (endpoint.port or 80) != self.port):
            raise ValueError("sender.json 的地址与当前项目的本机 HTTP 端口不一致")

    def _watch(self):
        # Pairing may happen after the web server starts. A previous sender's
        # final heartbeat can also outlive it briefly during a project restart.
        while not self.stopping.is_set():
            try:
                with self.lock:
                    running = self.child is not None and self.child.poll() is None
                if not running and self.config_path.is_file():
                    self.start(automatic=True)
            except (OSError, ValueError, sqlite3.Error):
                # The connection page's start action reports validation errors.
                pass
            self.stopping.wait(10)

    def start(self, *, automatic=False):
        with self.lock:
            if self.stopping.is_set():
                raise ValueError("项目正在关闭")
            if self.child is not None:
                if self.child.poll() is None:
                    return {"started": False, "already_running": True, **self.health()}
                self._release()
            health = self.health()
            if health["online"]:
                if not automatic or not self.windows:
                    return {"started": False, "already_running": True, **health}
                # A heartbeat can survive a hard shutdown for its lease TTL.
                # A live desktop worker also holds this OS lock.
                try:
                    with AgentInstanceLock():
                        pass
                except SenderInstanceBusy:
                    return {"started": False, "already_running": True, **health}
            if not self.windows:
                raise ValueError("请在已配对的 Windows 宿主机上启动执行端")
            try:
                config = load_config(self.config_path)
            except (OSError, ValueError):
                raise ValueError("本机执行端尚未配置，请先生成令牌并保存 sender.json") from None
            self.validate_address(config["base_url"])
            if not self.authorized(config["token"]):
                raise ValueError("sender.json 与当前执行端令牌不匹配，请重新生成令牌并保存")
            try:
                self.job = ProcessJob()
                self.child = self.job.popen(
                    [sys.executable, "-m", "film_share.sender_supervisor", "--config", str(self.config_path)],
                    cwd=Path(__file__).resolve().parents[1], stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    env={**os.environ, "BINDING_PROJECT_SENDER": "1"},
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except OSError:
                self._release()
                raise ValueError("执行端启动失败，请检查本机 Python 环境和执行端配置") from None
            return {"started": True, "already_running": False, **health}

    def _release(self):
        if self.job is not None:
            # This handle owns only the supervisor we launched and its descendants.
            self.job.close()
            self.job = None
        if self.child is not None:
            self.child.wait()
            self.child = None

    def close(self):
        self.stopping.set()
        with self.lock:
            self._release()
        if self.monitor is not None:
            self.monitor.join()
