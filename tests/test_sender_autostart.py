import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


@unittest.skipUnless(os.name == "nt", "Windows Task Scheduler installer")
class SenderAutostartTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "repo & ' quoted"
        self.scripts = self.root / "scripts"
        self.scripts.mkdir(parents=True)
        self.installer = self.scripts / "Install-SenderAutostart.ps1"
        source = Path(__file__).resolve().parents[1] / "scripts" / self.installer.name
        self.assertTrue(source.is_file(), "The current-user autostart installer is missing")
        shutil.copy2(source, self.installer)
        self.config = self.root / "config & ' quoted" / "sender.json"
        self.config.parent.mkdir()
        self.config.write_text(json.dumps({"base_url": "http://127.0.0.1:18679", "token": "fixture-private-token"}), encoding="utf-8")
        self.capture = self.root / "registration.json"
        self.runner_capture = self.root / "runner.json"
        # Evaluate the actual encoded action with a harmless fixture runner.
        (self.scripts / "Run-Sender.ps1").write_text("""param($ConfigPath, $PythonPath)
[IO.File]::WriteAllText($env:BINDING_FIXTURE_CAPTURE, (@{config=$ConfigPath; python=$PythonPath; cwd=(Get-Location).Path} | ConvertTo-Json))
""", encoding="utf-8-sig")
        self.harness = self.root / "harness.ps1"
        self.harness.write_text("""param($Installer, $ConfigPath, $PythonPath, $CapturePath, $Mode)
$ErrorActionPreference='Stop'
$global:bindingTestRegistration=$null
$global:bindingTestStarted=$false
function Get-ScheduledTask { param($TaskName, $ErrorAction) if ($Mode -eq 'existing') { return @{TaskName=$TaskName} } }
function New-ScheduledTaskAction { param($Execute,$Argument,$WorkingDirectory) return [PSCustomObject]$PSBoundParameters }
function New-ScheduledTaskTrigger { param([switch]$AtLogOn,$User) return [PSCustomObject]$PSBoundParameters }
function New-ScheduledTaskPrincipal { param($UserId,$LogonType,$RunLevel) return [PSCustomObject]$PSBoundParameters }
function New-ScheduledTaskSettingsSet { param([switch]$AllowStartIfOnBatteries,[switch]$DontStopIfGoingOnBatteries,[switch]$StartWhenAvailable,$MultipleInstances,$ExecutionTimeLimit,$RestartCount,$RestartInterval) return [PSCustomObject]$PSBoundParameters }
function Register-ScheduledTask { param($TaskName,$Action,$Trigger,$Principal,$Settings,$Description) $global:bindingTestRegistration=[PSCustomObject]$PSBoundParameters }
function Start-ScheduledTask { param($TaskName) $global:bindingTestStarted=$true }
try {
  & $Installer -ConfigPath $ConfigPath -PythonPath $PythonPath -StartNow:($Mode -eq 'start') -WhatIf:($Mode -eq 'whatif') | Out-Null
  [IO.File]::WriteAllText($CapturePath, (@{registration=$global:bindingTestRegistration; started=$global:bindingTestStarted} | ConvertTo-Json -Depth 10))
} catch {
  [IO.File]::WriteAllText($CapturePath, (@{error=$_.Exception.Message; registration=$global:bindingTestRegistration; started=$global:bindingTestStarted} | ConvertTo-Json -Depth 10))
  exit 3
}
""", encoding="utf-8-sig")
        self.powershell = shutil.which("powershell.exe")

    def tearDown(self):
        self.temp.cleanup()

    def install(self, mode="install"):
        result = subprocess.run([self.powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(self.harness), str(self.installer), str(self.config), sys.executable, str(self.capture), mode], capture_output=True, timeout=30)
        return result.returncode, json.loads(self.capture.read_text(encoding="utf-8-sig"))

    def test_registration_uses_current_user_interactive_limited_task_without_starting(self):
        code, data = self.install()
        self.assertEqual(code, 0, data)
        registration = data["registration"]
        self.assertEqual(registration["Principal"]["RunLevel"], "Limited")
        self.assertEqual(registration["Principal"]["LogonType"], "Interactive")
        self.assertEqual(registration["Trigger"]["User"], registration["Principal"]["UserId"])
        # PowerShell can expand a Windows 8.3 TEMP alias to its long name.
        # Check the actual directory, retaining the quote-heavy path fixture.
        self.assertTrue(Path(registration["Action"]["WorkingDirectory"]).samefile(self.root))
        self.assertEqual(registration["Settings"]["MultipleInstances"], "IgnoreNew")
        self.assertFalse(data["started"])
        self.assertNotIn("fixture-private-token", self.capture.read_text(encoding="utf-8-sig"))

    @unittest.skipUnless(os.getenv('BINDING_TEST_TASK_SCHEDULER') == '1',
                         'requires an interactive Windows PowerShell task-scheduler fixture')
    def test_encoded_hidden_action_preserves_spaces_apostrophes_and_working_directory(self):
        code, data = self.install()
        self.assertEqual(code, 0, data)
        action = data["registration"]["Action"]
        self.assertIn("-WindowStyle Hidden", action["Argument"])
        encoded = action["Argument"].split("-EncodedCommand ", 1)[1]
        self.assertIn("Run-Sender.ps1", base64.b64decode(encoded).decode("utf-16-le"))
        environment = {**os.environ, "BINDING_FIXTURE_CAPTURE": str(self.runner_capture)}
        # Actual Task Scheduler launches this exact encoded command. Execute it
        # against the fixture runner; all scheduler functions above are fakes.
        result = subprocess.run([action["Execute"], *action["Argument"].split()], cwd=self.root, env=environment, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        captured = json.loads(self.runner_capture.read_text(encoding="utf-8-sig"))
        self.assertTrue(Path(captured["config"]).samefile(self.config))
        self.assertTrue(Path(captured["python"]).samefile(sys.executable))
        self.assertTrue(Path(captured["cwd"]).samefile(self.root))

    def test_start_now_is_explicit_and_whatif_installs_nothing(self):
        code, data = self.install("start")
        self.assertEqual(code, 0, data)
        self.assertTrue(data["started"])
        code, data = self.install("whatif")
        self.assertEqual(code, 0, data)
        self.assertIsNone(data["registration"])
        self.assertFalse(data["started"])

    def test_existing_task_is_preserved(self):
        code, data = self.install("existing")
        self.assertEqual(code, 3)
        self.assertIsNone(data["registration"])
        self.assertFalse(data["started"])

    def test_remote_configuration_is_rejected_before_registration(self):
        self.config.write_text(json.dumps({"base_url": "https://remote.example", "token": "fixture-private-token"}), encoding="utf-8")
        code, data = self.install()
        self.assertEqual(code, 3)
        self.assertIsNone(data["registration"])
        self.assertFalse(data["started"])
        self.assertNotIn("fixture-private-token", self.capture.read_text(encoding="utf-8-sig"))

    def test_runner_preserves_arguments_and_child_exit_code(self):
        runner = Path(__file__).resolve().parents[1] / "scripts" / "Run-Sender.ps1"
        self.harness.write_text("""param($Runner, $ConfigPath)
$ErrorActionPreference='Stop'
function Invoke-FixturePython {
  [IO.File]::WriteAllText($env:BINDING_FIXTURE_CAPTURE, (@{args=$args; cwd=(Get-Location).Path} | ConvertTo-Json))
  $global:LASTEXITCODE=17
}
& $Runner -ConfigPath $ConfigPath -PythonPath Invoke-FixturePython
exit $LASTEXITCODE
""", encoding="utf-8-sig")
        result = subprocess.run([self.powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(self.harness), str(runner), str(self.config)], cwd=self.root, env={**os.environ, "BINDING_FIXTURE_CAPTURE": str(self.runner_capture)}, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 17, result.stderr)
        captured = json.loads(self.runner_capture.read_text(encoding="utf-8-sig"))
        self.assertEqual(captured["args"][:3], ["-m", "film_share.sender_supervisor", "--config"])
        self.assertEqual(len(captured["args"]), 4)
        self.assertTrue(Path(captured["args"][3]).samefile(self.config))
        self.assertTrue(Path(captured["cwd"]).samefile(runner.parents[1]))

    @unittest.skipUnless(os.getenv('BINDING_TEST_TASK_SCHEDULER') == '1',
                         'requires an interactive Windows PowerShell task-scheduler fixture')
    def test_scheduled_action_reports_supervisor_failure_to_task_scheduler(self):
        (self.scripts / "Run-Sender.ps1").write_text("param($ConfigPath, $PythonPath)\nexit 17\n", encoding="utf-8-sig")
        code, data = self.install()
        self.assertEqual(code, 0, data)
        action = data["registration"]["Action"]
        result = subprocess.run([action["Execute"], *action["Argument"].split()], cwd=self.root, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 17, result.stderr)

    def test_uninstaller_whatif_preserves_task_and_uninstall_preserves_config(self):
        uninstaller = Path(__file__).resolve().parents[1] / "scripts" / "Uninstall-SenderAutostart.ps1"
        self.harness.write_text("""param($Uninstaller, $CapturePath, $Mode)
$global:bindingStopped=$false
$global:bindingRemoved=$false
function Get-ScheduledTask { param($TaskName,$ErrorAction) return @{TaskName=$TaskName} }
function Stop-ScheduledTask { param($TaskName,$ErrorAction) $global:bindingStopped=$true }
function Unregister-ScheduledTask { param($TaskName,[switch]$Confirm) $global:bindingRemoved=$true }
& $Uninstaller -WhatIf:($Mode -eq 'whatif') | Out-Null
[IO.File]::WriteAllText($CapturePath, (@{stopped=$global:bindingStopped; removed=$global:bindingRemoved} | ConvertTo-Json))
""", encoding="utf-8-sig")
        before = self.config.read_bytes()
        for mode, expected in (("whatif", False), ("uninstall", True)):
            result = subprocess.run([self.powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(self.harness), str(uninstaller), str(self.capture), mode], capture_output=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            data = json.loads(self.capture.read_text(encoding="utf-8-sig"))
            self.assertEqual(data, {"stopped": expected, "removed": expected})
            self.assertEqual(self.config.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
