"""Keep Binding's bundled web and engine process alive."""
from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from http.client import HTTPConnection
from pathlib import Path

from .sender_transport import AgentInstanceLock, SenderInstanceBusy

ROOT = Path(__file__).resolve().parents[1]


def _atomic_json(path: Path, value: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _write_status(path, state, child=None, restart_count=0, last_exit_code=None):
    _atomic_json(path, {
        "state": state,
        "supervisor_pid": os.getpid(),
        "child_pid": child.pid if child is not None else None,
        "restart_count": restart_count,
        "last_exit_code": last_exit_code,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "health_scope": "process_liveness_and_local_health",
    })


def _stop_child(child):
    if child is None or child.poll() is not None:
        return
    child.terminate()
    try:
        child.wait(timeout=10)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait(timeout=10)


def _health(host, port):
    address = "127.0.0.1" if host == "0.0.0.0" else host
    connection = HTTPConnection(address, port, timeout=1)
    try:
        connection.request("GET", "/api/health/live")
        response = connection.getresponse()
        if response.status != 200:
            return False
        return json.loads(response.read(65536)).get("ok") is True
    except (OSError, ValueError):
        return False
    finally:
        connection.close()


def supervise(host, port, data_dir, python_path=None, status_file=None,
              log_file=None, *, stop_event=None, restart_delay=3,
              max_restart_delay=60, poll_seconds=5):
    data_dir = Path(data_dir).expanduser().resolve()
    status_file = Path(status_file or data_dir / "binding-supervisor-status.json").expanduser().resolve()
    log_file = Path(log_file or data_dir / "binding-supervisor.log").expanduser().resolve()
    python_path = str(Path(python_path or sys.executable).expanduser().resolve())
    stop_event = stop_event if stop_event is not None else threading.Event()
    if restart_delay <= 0 or max_restart_delay < restart_delay or poll_seconds <= 0:
        raise ValueError("网页监督进程的轮询与重启间隔无效")
    lock_root = Path(os.getenv("LOCALAPPDATA") or Path.home()) / "Binding"
    child = None
    restarts = 0
    last_exit = None
    try:
        with AgentInstanceLock(lock_root / "binding-supervisor.lock"):
            delay = restart_delay
            while not stop_event.is_set():
                if child is None and _health(host, port):
                    _write_status(status_file, "monitoring", restart_count=restarts, last_exit_code=last_exit)
                    stop_event.wait(poll_seconds)
                    continue
                _write_status(status_file, "starting", restart_count=restarts, last_exit_code=last_exit)
                log_file.parent.mkdir(parents=True, exist_ok=True)
                with log_file.open("ab", buffering=0) as output:
                    child = subprocess.Popen(
                        [python_path, "-m", "film_share", "start", "--host", host,
                         "--port", str(port), "--data-dir", str(data_dir)],
                        cwd=str(ROOT), stdin=subprocess.DEVNULL,
                        stdout=output, stderr=subprocess.STDOUT,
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
    except SenderInstanceBusy:
        return 2
    except (OSError, ValueError):
        _stop_child(child)
        _write_status(status_file, "failed", restart_count=restarts, last_exit_code=last_exit)
        return 2


def main(argv=None):
    parser = argparse.ArgumentParser(description="监督 Binding 网页和内置引擎")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18679)
    parser.add_argument("--data-dir", default="data")
    parser.add_argument("--python-path")
    parser.add_argument("--status-file")
    parser.add_argument("--log-file")
    args = parser.parse_args(argv)
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    return supervise(args.host, args.port, args.data_dir, args.python_path,
                      args.status_file, args.log_file, stop_event=stop)


if __name__ == "__main__":
    raise SystemExit(main())
