import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


@unittest.skipUnless(os.name == 'nt', 'Windows Binding launcher')
class BindingLauncherTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve() / "repo & ' quoted"
        scripts = self.root / 'scripts'
        scripts.mkdir(parents=True)
        self.launcher = scripts / 'Start-Binding.ps1'
        source = Path(__file__).resolve().parents[1] / 'scripts' / self.launcher.name
        if source.exists():
            shutil.copy2(source, self.launcher)
        module = self.root / 'film_share'
        module.mkdir()
        (module / '__init__.py').write_text('')
        (module / '__main__.py').write_text(
            'import json,os,sys\n'
            'from pathlib import Path\n'
            'Path(os.environ["BINDING_FIXTURE_CAPTURE"]).write_text(json.dumps({"args":sys.argv[1:],"cwd":os.getcwd()}))\n'
            'sys.exit(int(os.environ.get("BINDING_FIXTURE_EXIT", "0")))\n', encoding='utf-8')
        self.capture = self.root / 'capture.json'
        self.environment = {**os.environ, 'BINDING_FIXTURE_CAPTURE': str(self.capture)}
        self.environment.pop('BINDING_PYTHON', None)
        self.powershell = shutil.which('powershell.exe')

    def launch(self, *arguments, environment=None):
        return subprocess.run([self.powershell, '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                               '-File', str(self.launcher), *arguments], cwd=self.temp.name,
                              env=environment or self.environment, capture_output=True, timeout=30)

    def test_fixed_root_data_and_integrated_command_from_another_directory(self):
        result = self.launch('-PythonPath', sys.executable)
        self.assertEqual(result.returncode, 0, result.stderr)
        captured = json.loads(self.capture.read_text())
        self.assertTrue(Path(captured['cwd']).samefile(self.root))
        self.assertEqual(captured['args'], ['start', '--host', '127.0.0.1', '--port', '18679',
                                            '--data-dir', str(self.root / 'data')])

    def test_custom_relative_data_is_based_on_project_and_child_failure_is_preserved(self):
        result = self.launch('-PythonPath', sys.executable, '-DataDir', 'private data', '-Port', '18681',
                             environment={**self.environment, 'BINDING_FIXTURE_EXIT': '17'})
        self.assertEqual(result.returncode, 17, result.stderr)
        captured = json.loads(self.capture.read_text())
        self.assertEqual(captured['args'][-1], str(self.root / 'private data'))
        self.assertEqual(captured['args'][4], '18681')

    def test_check_validates_environment_without_starting_service_or_creating_data(self):
        result = self.launch('-PythonPath', sys.executable, '-Check')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.capture.exists())
        self.assertFalse((self.root / 'data').exists())

    def test_missing_project_environment_does_not_fall_back_to_system_python(self):
        result = self.launch()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.capture.exists())
        self.assertIn(b'.venv', result.stderr)

    def test_environment_override_can_select_local_interpreter(self):
        result = self.launch(environment={**self.environment, 'BINDING_PYTHON': sys.executable})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.capture.exists())
