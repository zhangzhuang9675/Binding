"""Keep the desktop sender alive in the current interactive Windows session.

Only an exited child is restarted. A live child is never killed for a missed
heartbeat: it may be in the middle of a desktop gesture. Delivery recovery and
the durable outcome journal remain the sender's responsibility.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from .sender_agent import load_config
from .sender_transport import AgentInstanceLock, SenderInstanceBusy, normalize_base_url


def _write_status(path, state, child=None, restart_count=0, last_exit_code=None):
    value = {
        "state": state,
        "supervisor_pid": os.getpid(),
        "child_pid": child.pid if child is not None else None,
        "restart_count": restart_count,
        "last_exit_code": last_exit_code,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "health_scope": "process_liveness_only",
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    # Readers always see a complete JSON object, including after an interruption.
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, prefix=path.name + ".", suffix=".tmp", delete=False) as output:
        temp_path = Path(output.name)
        json.dump(value, output, ensure_ascii=False, indent=2)
        output.write("\n")
    try:
        os.replace(temp_path, path)
    finally:
        temp_path.unlink(missing_ok=True)


def _stop_child(child):
    if child is None or child.poll() is not None:
        return
    child.terminate()
    try:
        child.wait(timeout=10)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait(timeout=10)


def supervise(config_path, status_file=None, *, stop_event=None, restart_delay=3, max_restart_delay=60, poll_seconds=5):
    """Supervise one sender; return 0 on an operator stop, 2 on startup failure.

    ``status_file`` describes child process liveness, not successful delivery or
    backend connectivity. The server's authenticated heartbeat supplies those
    details. Sender output is retained locally beside the configuration.
    """
    config_path = Path(config_path).expanduser().resolve()
    status_file = Path(status_file).expanduser().resolve() if status_file else config_path.with_name("sender-supervisor-status.json")
    log_path = config_path.with_name("sender-supervisor.log")
    if status_file in (config_path, log_path) or config_path == log_path:
        raise ValueError("状态、日志与配置文件必须使用不同路径")
    if restart_delay <= 0 or max_restart_delay < restart_delay or poll_seconds <= 0:
        raise ValueError("监督进程轮询与重启间隔无效")
    stop_event = stop_event if stop_event is not None else threading.Event()
    lock_root = Path(os.getenv("LOCALAPPDATA") or Path.home()) / "Binding"
    child = None
    restarts = 0
    last_exit = None
    try:
        # Separate from the sender's own foreground-session lock. This prevents
        # competing supervisors while preserving compatibility with manual runs.
        with AgentInstanceLock(lock_root / "sender-supervisor.lock"):
            try:
                config = load_config(config_path)
                normalize_base_url(config["base_url"])
                delay = restart_delay
                while not stop_event.is_set():
                    _write_status(status_file, "starting", restart_count=restarts, last_exit_code=last_exit)
                    # Keep one previous log. Rotation occurs only between child
                    # processes, so Windows never renames an open log handle.
                    if log_path.exists() and log_path.stat().st_size > 2 * 1024 * 1024:
                        os.replace(log_path, log_path.with_suffix(".log.1"))
                    with log_path.open("ab", buffering=0) as output:
                        child = subprocess.Popen(
                            [sys.executable, "-m", "film_share.sender_agent", "--config", str(config_path)],
                            cwd=str(Path(__file__).resolve().parents[1]),
                            stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                        )
                        started_at = time.monotonic()
                        while not stop_event.is_set():
                            code = child.poll()
                            if code is not None:
                                last_exit = code
                                child.wait()
                                child = None
                                break
                            _write_status(status_file, "running", child, restarts, last_exit)
                            stop_event.wait(poll_seconds)
                        if stop_event.is_set():
                            _stop_child(child)
                            child = None
                            break
                    if time.monotonic() - started_at >= 60:
                        delay = restart_delay
                    restarts += 1
                    _write_status(status_file, "restarting", restart_count=restarts, last_exit_code=last_exit)
                    if stop_event.wait(delay):
                        break
                    delay = min(max_restart_delay, delay * 2)
                _write_status(status_file, "stopped", restart_count=restarts, last_exit_code=last_exit)
                return 0
            except (OSError, ValueError):
                # Never copy configuration values or exception text into health
                # output. Child output remains in the local operator log.
                _stop_child(child)
                _write_status(status_file, "failed", restart_count=restarts, last_exit_code=last_exit)
                return 2
            finally:
                _stop_child(child)
    except SenderInstanceBusy:
        return 2


def main(argv=None):
    parser = argparse.ArgumentParser(description="监督本机桌面发送执行端，退出后自动重启")
    parser.add_argument("--config", required=True, help="已配对的 sender.json 路径")
    parser.add_argument("--status-file", help="只包含进程健康信息的本地 JSON 文件")
    args = parser.parse_args(argv)
    stop = threading.Event()

    def request_stop(_signum, _frame):
        stop.set()

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)
    try:
        return supervise(args.config, args.status_file, stop_event=stop)
    except (ValueError, OSError):
        if sys.stderr:
            print("无法启动发送监督进程，请检查配置路径和文件权限", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
