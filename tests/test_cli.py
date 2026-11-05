import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class CliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.temp.name) / "state.sqlite3")

    def tearDown(self):
        self.temp.cleanup()

    def run_cli(self, *args):
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "CAS_TOKEN": "must-not-print-token"}
        return subprocess.run([sys.executable, "-m", "film_share", *args], cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8")

    def test_import_review_confirm_and_reopen(self):
        inventory = Path(self.temp.name) / "inventory.json"
        inventory.write_text(json.dumps([{"drive": "quark", "account": "q", "folder_id": "f1", "name": "示-例-剧", "path": "/资料/示-例-剧"}]), encoding="utf-8")
        imported = self.run_cli("import-inventory", "--db", self.db, "--file", str(inventory))
        self.assertEqual(imported.returncode, 0, imported.stderr)
        args = ("--db", self.db, "--title", "示例剧", "--year", "2026", "--season", "1")
        review = self.run_cli("match", *args)
        self.assertEqual(review.returncode, 0, review.stderr)
        self.assertEqual(json.loads(review.stdout)["status"], "review")
        confirmed = self.run_cli("confirm-match", *args, "--drive", "quark", "--account", "q", "--folder-id", "f1")
        self.assertEqual(confirmed.returncode, 0, confirmed.stderr)
        match = self.run_cli("match", *args)
        self.assertEqual(json.loads(match.stdout)["status"], "confirmed")

    def test_plan_transfer_needs_no_credentials_and_creates_no_database(self):
        result = self.run_cli("plan-transfer", "--work-key", "example:2026", "--drive", "quark", "--account", "q", "--source", "https://pan.quark.cn/s/example?pwd=secret-code", "--save-path", "/影视/原名")
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["status"], "dry_run")
        self.assertEqual(data["task"]["replace"], "")
        self.assertEqual(data["task"]["savepath"], "/影视/原名")
        self.assertNotIn("secret-code", result.stdout + result.stderr)
        self.assertNotIn("must-not-print-token", result.stdout + result.stderr)
        self.assertFalse(Path(self.db).exists())

    def test_invalid_inventory_does_not_partially_import(self):
        inventory = Path(self.temp.name) / "bad.json"
        inventory.write_text(json.dumps([
            {"drive": "quark", "account": "q", "folder_id": "f1", "name": "示例剧", "path": "/示例剧"},
            {"drive": "not-a-drive"},
        ]), encoding="utf-8")
        result = self.run_cli("import-inventory", "--db", self.db, "--file", str(inventory))
        self.assertEqual(result.returncode, 2)
        self.assertFalse(Path(self.db).exists())

    def test_help_does_not_advertise_unimplemented_publishing(self):
        result = self.run_cli("--help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("plan-transfer", result.stdout)
        self.assertNotIn("publish", result.stdout)


if __name__ == "__main__":
    unittest.main()
