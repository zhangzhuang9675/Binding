"""Keep Binding's bundled web and engine process alive."""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
import json
import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from http.client import HTTPConnection
from pathlib import Path

from .engine_runtime import ProcessJob
from .sender_agent import _atomic_json
from .sender_transport import AgentInstanceLock, SenderInstanceBusy

ROOT = Path(__file__).resolve().parents[1]


def _write_status(path, state, session, child=None, restart_count=0, last_exit_code=None, external=False):
    _atomic_json(path, {
        "state": state,
        "session": session,
        "external_service": external,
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


def _status_path(data_dir, status_file=None):
    return Path(status_file or Path(data_dir).expanduser() / "binding-supervisor-status.json").expanduser().resolve()


def _request_path(status_path, session):
    return status_path.with_name(f".{status_path.name}.{session}.stop")


@contextmanager
def _listen_for_stop(request, stop):
    # Wake even during a lengthy restart backoff. A nonce targets one run of
    # this particular data directory, including when a previous stop was interrupted.
    finished = threading.Event()

    def listen():
        while not finished.wait(.2):
            if request.is_file():
                stop.set()
                return

    listener = threading.Thread(target=listen, name="binding-stop-control", daemon=True)
    listener.start()
    try:
        yield
    finally:
        finished.set()
        listener.join()
        request.unlink(missing_ok=True)


def stop_supervisor(host, port, data_dir, status_file=None, *, timeout=25):
    """Request shutdown of the identified owner and wait for its acknowledgement."""
    status = _status_path(data_dir, status_file)
    try:
        try:
            current = json.loads(status.read_text(encoding="utf-8"))
        except FileNotFoundError:
            current = {"state": "stopped"}
        if not isinstance(current, dict):
            raise ValueError("状态文件格式错误")
        if current.get("state") in ("stopped", "failed"):
            if _health(host, port):
                print("检测到另行启动的 Binding 服务，请在它的启动窗口按 Ctrl+C。")
                return 1
            print("Binding 项目已停止。")
            return 0
        session = current.get("session")
        if not isinstance(session, str) or len(session) != 32 or any(c not in "0123456789abcdef" for c in session):
            print("当前监督进程没有本地停止控制，请用原启动方式关闭项目后再启动。", file=sys.stderr)
            return 2
        request = _request_path(status, session)
        request.touch()
        deadline = time.monotonic() + timeout
        while True:
            current = json.loads(status.read_text(encoding="utf-8"))
            if not isinstance(current, dict) or current.get("session") != session:
                print("指定的项目运行已结束，新的运行需要单独停止。", file=sys.stderr)
                return 1
            if current.get("state") in ("stopped", "failed"):
                if current.get("external_service"):
                    print("项目监督进程已停止。另行启动的 Binding 服务请在它的启动窗口按 Ctrl+C。")
                    return 1
                print("Binding 项目已停止。")
                return 0
            if time.monotonic() >= deadline:
                print("已请求停止，尚未收到该项目监督进程的关闭确认。", file=sys.stderr)
                return 1
            time.sleep(.1)
    except (OSError, ValueError):
        print("无法读取当前项目监督进程的状态或写入停止请求。", file=sys.stderr)
        return 2


def supervise(host, port, data_dir, python_path=None, status_file=None,
              log_file=None, *, stop_event=None, restart_delay=3,
              max_restart_delay=60, poll_seconds=5):
    data_dir = Path(data_dir).expanduser().resolve()
    status_file = _status_path(data_dir, status_file)
    log_file = Path(log_file or data_dir / "binding-supervisor.log").expanduser().resolve()
    python_path = str(Path(python_path or sys.executable).expanduser().resolve())
    stop_event = stop_event if stop_event is not None else threading.Event()
    if restart_delay <= 0 or max_restart_delay < restart_delay or poll_seconds <= 0:
        raise ValueError("网页监督进程的轮询与重启间隔无效")
    lock_root = Path(os.getenv("LOCALAPPDATA") or Path.home()) / "Binding"
    session = uuid.uuid4().hex
    restarts = 0
    last_exit = None
    external = False

    def status(state, child=None):
        _write_status(status_file, state, session, child, restarts, last_exit, external)

    try:
        with AgentInstanceLock(lock_root / "binding-supervisor.lock"):
            with _listen_for_stop(_request_path(status_file, session), stop_event):
                try:
                    delay = restart_delay
                    while not stop_event.is_set():
                        external = _health(host, port)
                        if external:
                            status("monitoring")
                            stop_event.wait(poll_seconds)
                            continue
                        status("starting")
                        log_file.parent.mkdir(parents=True, exist_ok=True)
                        with log_file.open("ab", buffering=0) as output, closing(ProcessJob()) as job:
                            child = job.popen(
                                [python_path, "-m", "film_share", "start", "--host", host,
                                 "--port", str(port), "--data-dir", str(data_dir)],
                                cwd=str(ROOT), stdin=subprocess.DEVNULL,
                                stdout=output, stderr=subprocess.STDOUT,
                                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                                env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                            )
                            started_at = time.monotonic()
                            try:
                                while not stop_event.is_set():
                                    code = child.poll()
                                    if code is not None:
                                        last_exit = code
                                        child.wait()
                                        break
                                    status("running", child)
                                    stop_event.wait(poll_seconds)
                            finally:
                                _stop_child(child)
                        if stop_event.is_set():
                            break
                        if time.monotonic() - started_at >= 60:
                            delay = restart_delay
                        restarts += 1
                        status("restarting")
                        if stop_event.wait(delay):
                            break
                        delay = min(max_restart_delay, delay * 2)
                    status("stopped")
                    return 0
                except (OSError, ValueError):
                    status("failed")
                    return 2
    except SenderInstanceBusy:
        return 2
    except OSError:
        return 2


def main(argv=None):
    parser = argparse.ArgumentParser(description="监督 Binding 网页和内置引擎")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18679)
    parser.add_argument("--data-dir", "-DataDir", default="data")
    parser.add_argument("--stop", action="store_true", help="停止本次项目及其托管的进程")
    parser.add_argument("--python-path")
    parser.add_argument("--status-file")
    parser.add_argument("--log-file")
    args = parser.parse_args(argv)
    if args.stop:
        return stop_supervisor(args.host, args.port, args.data_dir, args.status_file)
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    return supervise(args.host, args.port, args.data_dir, args.python_path,
                      args.status_file, args.log_file, stop_event=stop)


if __name__ == "__main__":
    raise SystemExit(main())
