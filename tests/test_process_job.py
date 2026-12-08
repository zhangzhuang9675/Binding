import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from film_share.engine_runtime import ProcessJob


# Use the interpreter binary directly: the venv redirector is a separate
# process on Windows and doesn't own the Job handle in the owner-death test.
PYTHON = getattr(sys, '_base_executable', None) or sys.executable
WORKER = """\
import json, os, subprocess, sys, time
from pathlib import Path
child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
marker = Path(sys.argv[1])
stage = marker.with_suffix('.tmp')
stage.write_text(json.dumps([os.getpid(), child.pid]), encoding='utf-8')
stage.replace(marker)
time.sleep(30)
"""


@unittest.skipUnless(os.name == 'nt', 'Windows Job object process ownership')
class ProcessJobTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.marker = Path(self.directory.name) / 'ready.json'
        self.command = [PYTHON, '-c', WORKER, str(self.marker)]

    def open_tree(self, process):
        import _winapi

        deadline = time.monotonic() + 10
        while not self.marker.exists():
            if process.poll() is not None or time.monotonic() >= deadline:
                self.fail('Fixture worker failed to report its child within ten seconds')
            time.sleep(0.02)
        handles = []
        for pid in json.loads(self.marker.read_text(encoding='utf-8')):
            handle = _winapi.OpenProcess(0x100000 | 0x0001, False, pid)  # synchronize, terminate
            self.addCleanup(self.clean_fixture_process, handle)
            handles.append(handle)
        return handles

    @staticmethod
    def clean_fixture_process(handle):
        import _winapi
        try:
            if _winapi.WaitForSingleObject(handle, 0) == _winapi.WAIT_TIMEOUT:
                _winapi.TerminateProcess(handle, 99)
                _winapi.WaitForSingleObject(handle, 5000)
        finally:
            _winapi.CloseHandle(handle)

    def assert_tree_exited(self, handles):
        import _winapi
        for handle in handles:
            self.assertEqual(_winapi.WaitForSingleObject(handle, 5000), _winapi.WAIT_OBJECT_0)

    def test_close_terminates_managed_process_and_immediate_grandchild(self):
        job = ProcessJob()
        self.addCleanup(job.close)
        with job.popen(self.command, creationflags=subprocess.CREATE_NO_WINDOW) as process:
            handles = self.open_tree(process)
            job.close()
            self.assert_tree_exited(handles)
        with self.assertRaises(ValueError):
            job.popen(self.command)

    def test_abrupt_owner_exit_terminates_managed_process_and_grandchild(self):
        owner_code = ('import json,sys,time; from film_share.engine_runtime import ProcessJob; '
                      'job=ProcessJob(); child=job.popen(json.loads(sys.argv[1])); time.sleep(30)')
        root = Path(__file__).resolve().parents[1]
        with subprocess.Popen([PYTHON, '-c', owner_code, json.dumps(self.command)], cwd=root,
                              creationflags=subprocess.CREATE_NO_WINDOW) as owner:
            try:
                handles = self.open_tree(owner)
            finally:
                owner.kill()
                owner.wait(timeout=5)
            self.assert_tree_exited(handles)

    def test_setup_failure_terminates_suspended_process_before_it_can_run(self):
        job = ProcessJob()
        self.addCleanup(job.close)
        launched = []
        real_popen = subprocess.Popen

        def record(*args, **kwargs):
            process = real_popen(*args, **kwargs)
            launched.append(process)
            return process

        for target in ('film_share.engine_runtime.ProcessJob.add', 'film_share.engine_runtime._resume_initial_thread'):
            with self.subTest(failing=target), patch('film_share.engine_runtime.subprocess.Popen', side_effect=record), \
                 patch(target, side_effect=OSError('fixture failure')):
                with self.assertRaisesRegex(OSError, 'fixture failure'):
                    job.popen(self.command)
                self.assertIsNotNone(launched[-1].poll())
                self.assertFalse(self.marker.exists())
