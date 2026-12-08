"""Supervise the private, bundled CAS engine and Binding's public server.

Binding integration, 2026-11-05. Upstream sources remain in vendor unchanged.
"""
from __future__ import annotations

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .engine_runtime import ProcessJob
from .remote_library import service_identity

ROOT = Path(__file__).resolve().parents[1]
ENGINE_SOURCE = ROOT / 'vendor' / 'cloud-auto-save'
BASE_URL = 'http://127.0.0.1:18780'
ENGINE_PORT = 18780
ENGINE_LOG_MAX = 10 * 1024 * 1024
ENGINE_LOG_BACKUPS = 5


class PortUnavailable(RuntimeError):
    """Raised before startup when a required local service port is occupied."""


def _check_port_available(host: str, port: int) -> None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            # Reserve the whole Windows port during the probe: a loopback bind
            # can otherwise succeed alongside an existing wildcard listener.
            # The probe never listens or accepts connections.
            if os.name == 'nt' and hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            elif os.name != 'nt':
                # Match HTTPServer/Werkzeug so closed Linux connections in
                # TIME_WAIT do not block an otherwise valid immediate restart.
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind(('0.0.0.0' if os.name == 'nt' else host, port))
    except OSError:
        raise PortUnavailable(f'端口 {port} 已被占用，请先停止已有 Binding 实例后再启动') from None


def check_startup_ports(host: str, port: int) -> None:
    """Check both public and private ports before creating credentials or children."""
    if port == ENGINE_PORT:
        raise PortUnavailable(f'网页端口不能使用内置引擎专用端口 {ENGINE_PORT}')
    _check_port_available(host, port)
    _check_port_available('127.0.0.1', ENGINE_PORT)


def rotate_engine_log(path: Path) -> None:
    """Rotate the private engine log before opening a new child process."""
    if not path.exists() or path.stat().st_size <= ENGINE_LOG_MAX:
        return
    for index in range(ENGINE_LOG_BACKUPS, 0, -1):
        source = path.with_name(f'{path.name}.{index}') if index > 1 else path
        target = path.with_name(f'{path.name}.{index + 1}')
        if source.exists():
            if index == ENGINE_LOG_BACKUPS:
                source.unlink()
            else:
                source.replace(target)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def _atomic_create(path: Path, value: dict) -> None:
    """Publish a fully written private file without replacing an existing one."""
    fd, name = tempfile.mkstemp(prefix='.binding-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(name, path)
        except FileExistsError:
            pass
    finally:
        os.unlink(name)


def _import_username(config: Path) -> str:
    db_path = config / 'sync_records.db'
    if db_path.exists():
        with closing(sqlite3.connect(f'{db_path.as_uri()}?mode=ro', uri=True)) as db:
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if 'users' in tables:
                users = [row[0] for row in db.execute('SELECT username FROM users WHERE is_deleted=0')]
                if len(users) > 1:
                    raise ValueError('Multiple imported engine profiles; select one before bundling')
                if users:
                    return users[0]
            if 'app_config' in tables:
                row = db.execute("SELECT value FROM app_config WHERE key='quark_config'").fetchone()
                if row:
                    return json.loads(row[0]).get('webui', {}).get('username') or 'admin'
    config_file = config / 'quark_config.json'
    if config_file.exists():
        return json.loads(config_file.read_text(encoding='utf-8')).get('webui', {}).get('username') or 'admin'
    return 'admin'


def prepare_engine(data_dir: str | Path) -> dict:
    engine = Path(data_dir).resolve() / 'engine'
    for name in ('config', 'logs', 'datafiles'):
        (engine / name).mkdir(parents=True, exist_ok=True)
    credentials = engine / 'credentials.json'
    if not credentials.exists():
        username = _import_username(engine / 'config')
        password = secrets.token_urlsafe(36)
        token = hashlib.md5(f'token{username}{password}+-*/'.encode()).hexdigest()[8:24]
        _atomic_create(credentials, dict(base_url=BASE_URL, token=token, username=username, password=password))
    value = json.loads(credentials.read_text(encoding='utf-8'))
    if (set(value) != {'base_url', 'token', 'username', 'password'}
            or any(not isinstance(v, str) or not v for v in value.values())
            or value['base_url'] != BASE_URL
            or value['token'] != hashlib.md5(f"token{value['username']}{value['password']}+-*/".encode()).hexdigest()[8:24]):
        raise ValueError('Invalid bundled engine credentials file')
    credentials.chmod(0o600)
    config = engine / 'config'
    # DB remains authoritative; a safe fallback prevents upstream sample loading.
    _atomic_create(config / 'quark_config.json', {'accounts': [], 'tasklist': [], 'crontab': '0 8,18,20 * * *'})
    return value


def wait_ready(process, credentials: dict, timeout: float = 60) -> None:
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError('Bundled engine exited during startup')
        try:
            request = Request(BASE_URL + '/api/binding/capabilities', headers={
                'Accept': 'application/json', 'Authorization': 'Bearer ' + credentials['token']})
            with opener.open(request, timeout=1) as response:
                value = json.load(response)
                if value.get('success') and value.get('data', {}).get('full_baidu_pagination') and value.get('data', {}).get('bearer_auth') is True:
                    return
        except (OSError, ValueError):
            pass
        time.sleep(.2)
    raise RuntimeError('Bundled engine startup timed out')


def stop_process_tree(process) -> None:
    """Kill the entire private process group, including running transfer jobs."""
    if os.name == 'nt':
        subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    else:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        # The group may still contain grandchildren after its leader exited.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def run_bundle(host: str, port: int, data_dir: str | Path) -> int:
    data_dir = Path(data_dir).resolve()
    children = []
    old_handlers = {}
    process_job = None
    def interrupt(signum, frame):
        raise KeyboardInterrupt
    try:
        check_startup_ports(host, port)
        for signum in (signal.SIGINT, signal.SIGTERM):
            old_handlers[signum] = signal.signal(signum, interrupt)
        process_job = ProcessJob()
        credentials = prepare_engine(data_dir)
        engine = data_dir / 'engine'
        env = dict(os.environ)
        for key in ('CAS_BASE_URL', 'CAS_TOKEN', 'BINDING_ENGINE_FILE'):
            env.pop(key, None)
        env['PYTHONPATH'] = str(ROOT) + os.pathsep + env.get('PYTHONPATH', '')
        env['PATH'] = str(Path(sys.executable).parent) + os.pathsep + env.get('PATH', '')
        env['TZ'] = 'Asia/Shanghai'
        env['PYTHONUNBUFFERED'] = '1'
        env['PYTHONIOENCODING'] = 'utf-8'
        engine_env = dict(env, BINDING_FOLLOWUP_BRIDGE='1', CONFIG_PATH=str(engine/'config/quark_config.json'),
                          BINDING_REGISTRATION_DB=str(data_dir/'web.sqlite3'),
                          BINDING_REGISTRATION_SERVICE=service_identity(credentials['base_url'], credentials['token']),
                          SCRIPT_PATH=str(ENGINE_SOURCE/'quark_auto_save.py'),
                          BINDING_PYTHON=sys.executable, HOST='127.0.0.1', PORT='18780', DEBUG='false',
                          WEBUI_USERNAME=credentials['username'], WEBUI_PASSWORD=credentials['password'],
                          DATAFILES_DIR=str(engine/'datafiles'))
        options = {'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == 'nt' else {'start_new_session': True}
        # Upstream startup and task output stays in the private persistent log.
        log_path = engine/'logs/engine.log'
        rotate_engine_log(log_path)
        with log_path.open('a', encoding='utf-8') as log:
            log_path.chmod(0o600)
            child = process_job.popen([sys.executable, '-c', 'from integrations.cas_binding_bridge import main; import sys; main(sys.argv[1])', str(ENGINE_SOURCE/'app/run.py')], cwd=ENGINE_SOURCE, env=engine_env, stdout=log, stderr=subprocess.STDOUT, **options)
            children.append(child)
            wait_ready(child, credentials)
            env['BINDING_ENGINE_FILE'] = str(engine/'credentials.json')
            children.append(process_job.popen([sys.executable, '-m', 'film_share', 'serve', '--host', host, '--port', str(port), '--data-dir', str(data_dir)], cwd=ROOT, env=env, **options))
            while all(child.poll() is None for child in children):
                time.sleep(.2)
            print('Bundled service exited; stopping both services.', file=sys.stderr)
            return 1
    except KeyboardInterrupt:
        return 0
    except PortUnavailable as error:
        print(str(error), file=sys.stderr)
        return 1
    except Exception:
        # Exceptions from the engine can contain URLs or secrets. Keep this generic.
        print('Bundled startup failed; inspect the private engine log and configuration.', file=sys.stderr)
        return 1
    finally:
        if process_job is not None:
            process_job.close()
        for child in reversed(children):
            stop_process_tree(child)
        for signum, handler in old_handlers.items():
            signal.signal(signum, handler)
