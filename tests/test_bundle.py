from contextlib import closing
import io
import hashlib
import json
import os
import socket
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from film_share import bundle


class StartupPortTests(unittest.TestCase):
    def test_posix_probe_matches_http_server_address_reuse(self):
        with patch.object(bundle.os, 'name', 'posix'), patch.object(bundle.socket, 'socket') as factory:
            bundle._check_port_available('127.0.0.1', 18679)
        probe = factory.return_value.__enter__.return_value
        probe.setsockopt.assert_called_once_with(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind.assert_called_once_with(('127.0.0.1', 18679))

    @unittest.skipIf(os.name == 'nt', 'POSIX TIME_WAIT socket reuse')
    def test_closed_http_style_connection_can_be_restarted_immediately(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            port = listener.getsockname()[1]
            with socket.create_connection(('127.0.0.1', port), timeout=2) as client:
                connection, _ = listener.accept()
                connection.close()
                self.assertEqual(client.recv(1), b'')
        bundle._check_port_available('127.0.0.1', port)

    def test_web_cannot_use_the_fixed_internal_engine_port(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(bundle, 'prepare_engine') as prepare, patch.object(bundle.subprocess, 'Popen') as start, patch('sys.stderr', new_callable=io.StringIO) as error:
            self.assertEqual(bundle.run_bundle('127.0.0.1', 18780, temp), 1)
        prepare.assert_not_called()
        start.assert_not_called()
        self.assertIn('18780', error.getvalue())

    def test_real_occupied_socket_is_rejected(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            port = listener.getsockname()[1]
            with self.assertRaisesRegex(bundle.PortUnavailable, str(port)):
                bundle._check_port_available('127.0.0.1', port)

    def test_wildcard_and_loopback_occupancy_cannot_bypass_port_check(self):
        for existing, candidate in [('0.0.0.0', '127.0.0.1'), ('127.0.0.1', '0.0.0.0')]:
            with self.subTest(existing=existing, candidate=candidate), socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
                listener.bind((existing, 0))
                listener.listen()
                port = listener.getsockname()[1]
                with self.assertRaisesRegex(bundle.PortUnavailable, str(port)):
                    bundle._check_port_available(candidate, port)

    def test_occupied_web_or_engine_port_stops_before_data_and_child_start(self):
        for blocked in (18679, 18780):
            with self.subTest(port=blocked), tempfile.TemporaryDirectory() as temp:
                def bind(address):
                    if address[1] == blocked:
                        raise OSError('fixture port occupied')
                with patch('film_share.bundle.socket.socket') as socket, patch.object(bundle, 'prepare_engine', return_value={'username': 'fixture', 'password': 'fixture'}) as prepare, patch.object(bundle, 'ProcessJob'), patch.object(bundle.subprocess, 'Popen') as start, patch.object(bundle, 'wait_ready'), patch.object(bundle, 'stop_process_tree'), patch('sys.stderr', new_callable=io.StringIO) as error:
                    socket.return_value.__enter__.return_value.bind.side_effect = bind
                    self.assertEqual(bundle.run_bundle('127.0.0.1', 18679, temp), 1)
                prepare.assert_not_called()
                start.assert_not_called()
                self.assertIn(str(blocked), error.getvalue())


class BundleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # Windows runners may expose TEMP through an 8.3 short path; the
        # supervisor deliberately passes its resolved absolute path to CAS.
        self.root = Path(self.tmp.name).resolve()
        job_patch = patch.object(bundle, 'ProcessJob')
        job_patch.start()
        self.addCleanup(job_patch.stop)
        ports_patch = patch.object(bundle, 'check_startup_ports')
        ports_patch.start()
        self.addCleanup(ports_patch.stop)

    def test_fresh_install_has_empty_accounts_and_stable_private_credentials(self):
        first = bundle.prepare_engine(self.root)
        second = bundle.prepare_engine(self.root)
        self.assertEqual(first, second)
        self.assertEqual(first['base_url'], 'http://127.0.0.1:18780')
        self.assertEqual(first['token'], hashlib.md5(('token'+first['username']+first['password']+'+-*/').encode()).hexdigest()[8:24])
        self.assertGreaterEqual(len(first['password']), 32)
        config = json.loads((self.root/'engine/config/quark_config.json').read_text())
        self.assertEqual(config['accounts'], [])
        self.assertEqual(config['tasklist'], [])
        self.assertTrue(config['crontab'])

    def test_imported_json_preserved_and_custom_username_selected(self):
        path = self.root/'engine/config/quark_config.json'
        path.parent.mkdir(parents=True)
        original = '{"webui":{"username":"owner"},"tasklist":[{"taskname":"real"}]}'
        path.write_text(original)
        creds = bundle.prepare_engine(self.root)
        self.assertEqual(creds['username'], 'owner')
        self.assertEqual(path.read_text(), original)

    def test_existing_database_is_not_shadowed_by_seed_json(self):
        path = self.root/'engine/config/sync_records.db'
        path.parent.mkdir(parents=True)
        with closing(sqlite3.connect(path)) as db:
            db.execute('CREATE TABLE users (username TEXT, is_deleted INTEGER)')
            db.execute("INSERT INTO users VALUES ('custom', 0)")
            db.commit()
        self.assertEqual(bundle.prepare_engine(self.root)['username'], 'custom')
        self.assertEqual(json.loads((path.parent/'quark_config.json').read_text())['tasklist'], [])

    def test_partial_credentials_fail_closed(self):
        path = self.root/'engine/credentials.json'
        path.parent.mkdir(parents=True)
        path.write_text('{}')
        with self.assertRaises(ValueError):
            bundle.prepare_engine(self.root)

    def test_readiness_failure_stops_started_engine_and_returns_failure(self):
        class Process:
            pid = 123456
            def poll(self): return None
            def wait(self, timeout=None): return 0
        engine = Process()
        with patch.object(bundle.subprocess, 'Popen', return_value=engine) as start, patch.object(bundle, 'wait_ready', side_effect=RuntimeError('unavailable')), patch.object(bundle, 'stop_process_tree') as stop:
            self.assertEqual(bundle.run_bundle('127.0.0.1', 18679, self.root), 1)
        self.assertEqual(start.call_count, 1)
        stop.assert_called_once_with(engine)

    def test_either_child_exit_stops_both_and_returns_failure(self):
        class Process:
            pid = 123456
            def __init__(self, code): self.code = code
            def poll(self): return self.code
        engine, web = Process(None), Process(0)
        with patch.object(bundle.subprocess, 'Popen', side_effect=[engine, web]) as start, patch.object(bundle, 'wait_ready'), patch.object(bundle, 'stop_process_tree') as stop:
            self.assertEqual(bundle.run_bundle('127.0.0.1', 18679, self.root), 1)
        self.assertEqual(stop.call_count, 2)
        env = start.call_args_list[1].kwargs['env']
        self.assertEqual(env['BINDING_ENGINE_FILE'], str((self.root/'engine/credentials.json').resolve()))
        self.assertNotIn('CAS_TOKEN', env)

    def test_ambiguous_imported_profiles_fail_without_creating_credentials(self):
        path = self.root/'engine/config/sync_records.db'
        path.parent.mkdir(parents=True)
        with closing(sqlite3.connect(path)) as db:
            db.execute('CREATE TABLE users (username TEXT, is_deleted INTEGER)')
            db.executemany('INSERT INTO users VALUES (?, 0)', [('one',), ('two',)])
            db.commit()
        with self.assertRaisesRegex(ValueError, 'Multiple'):
            bundle.prepare_engine(self.root)
        self.assertFalse((self.root/'engine/credentials.json').exists())

    def test_binding_spawn_failure_cleans_up_engine(self):
        engine = object()
        with patch.object(bundle.subprocess, 'Popen', side_effect=[engine, OSError('failed')]), patch.object(bundle, 'wait_ready'), patch.object(bundle, 'stop_process_tree') as stop:
            self.assertEqual(bundle.run_bundle('127.0.0.1', 18679, self.root), 1)
        stop.assert_called_once_with(engine)

    def test_interrupt_cleans_up_started_engine(self):
        engine = object()
        with patch.object(bundle.subprocess, 'Popen', return_value=engine), patch.object(bundle, 'wait_ready', side_effect=KeyboardInterrupt), patch.object(bundle, 'stop_process_tree') as stop:
            self.assertEqual(bundle.run_bundle('127.0.0.1', 18679, self.root), 0)
        stop.assert_called_once_with(engine)

    def test_engine_exit_after_readiness_stops_web(self):
        class Process:
            pid = 123456
            def __init__(self, code): self.code = code
            def poll(self): return self.code
        engine, web = Process(2), Process(None)
        with patch.object(bundle.subprocess, 'Popen', side_effect=[engine, web]), patch.object(bundle, 'wait_ready'), patch.object(bundle, 'stop_process_tree') as stop:
            self.assertEqual(bundle.run_bundle('127.0.0.1', 18679, self.root), 1)
        self.assertEqual([call.args[0] for call in stop.call_args_list], [web, engine])

    def test_engine_arguments_and_environment_are_private_and_persistent(self):
        class Process:
            pid = 123456
            def poll(self): return None
        engine = Process()
        with patch.object(bundle.subprocess, 'Popen', return_value=engine) as start, patch.object(bundle, 'wait_ready', side_effect=KeyboardInterrupt), patch.object(bundle, 'stop_process_tree'):
            bundle.run_bundle('127.0.0.1', 18679, self.root)
        options = start.call_args.kwargs
        self.assertEqual(options['env']['HOST'], '127.0.0.1')
        self.assertEqual(options['env']['PORT'], '18780')
        self.assertEqual(options['env']['CONFIG_PATH'], str(self.root/'engine/config/quark_config.json'))
        self.assertEqual(options['env']['DATAFILES_DIR'], str(self.root/'engine/datafiles'))
        self.assertNotIn('CAS_TOKEN', options['env'])
        self.assertNotIn('WEBUI_PASSWORD', start.call_args.args[0])

    def test_readiness_uses_header_auth_and_requires_the_bearer_capability(self):
        import io
        import types
        from contextlib import closing
        requests = []
        replies = [
            {"success": True, "data": {"full_baidu_pagination": True}},
            {"success": True, "data": {"full_baidu_pagination": True, "bearer_auth": True}},
        ]
        def open_request(request, timeout):
            requests.append((request, timeout))
            return closing(io.BytesIO(json.dumps(replies.pop(0)).encode()))
        process = types.SimpleNamespace(poll=lambda: None)
        with patch.object(bundle, "build_opener", return_value=types.SimpleNamespace(open=open_request)), patch.object(bundle.time, "sleep"):
            bundle.wait_ready(process, {"token": "fixture-private-token"})
        self.assertEqual(len(requests), 2)
        for request, timeout in requests:
            self.assertEqual(request.full_url, "http://127.0.0.1:18780/api/binding/capabilities")
            self.assertEqual(request.get_header("Authorization"), "Bearer fixture-private-token")
            self.assertEqual(timeout, 1)

class ProcessTreeTests(unittest.TestCase):
    @unittest.skipUnless(__import__('os').name == 'nt', 'Windows job-object guarantee')
    def test_windows_job_kills_grandchild_after_leader_exits(self):
        import ctypes
        import subprocess
        import sys
        from film_share.engine_runtime import ProcessJob
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        kernel.OpenProcess.restype = ctypes.c_void_p
        kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        job = ProcessJob()
        process = subprocess.Popen([sys.executable, '-u', '-c', 'import subprocess,sys,time; p=subprocess.Popen([sys.executable,"-c","import time; time.sleep(120)"]); print(p.pid,flush=True); time.sleep(120)'], stdout=subprocess.PIPE, text=True)
        handle = None
        try:
            job.add(process)
            child_pid = int(process.stdout.readline())
            handle = kernel.OpenProcess(0x100000, False, child_pid)
            self.assertTrue(handle)
            process.terminate()
            process.wait(timeout=5)
            job.close()
            self.assertEqual(kernel.WaitForSingleObject(handle, 5000), 0)
        finally:
            job.close()
            if handle: kernel.CloseHandle(handle)
            process.stdout.close()
            if process.poll() is None: process.kill()
