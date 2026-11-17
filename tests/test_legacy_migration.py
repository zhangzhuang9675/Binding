import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class LegacyMigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.legacy = self.root / "legacy"
        self.legacy_config = self.legacy / "config"
        self.legacy_datafiles = self.legacy / "datafiles"
        self.legacy_config.mkdir(parents=True)
        self.legacy_datafiles.mkdir()
        self.target = self.root / "binding-data"

    def tearDown(self):
        self.temp.cleanup()

    def run_cli(self, *args):
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "CAS_TOKEN": "must-not-print-token"}
        return subprocess.run(
            [sys.executable, "-m", "film_share", *args],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )

    def write_legacy_config(self, *, with_db=True, users=1):
        accounts = [
            {"name": "百度账号", "drive_type": "baidu", "cookie": "private-cookie"},
            {"name": "夸克账号", "drive_type": "quark", "token": "private-token"},
        ]
        config = {
            "accounts": accounts,
            "tasklist": [{
                "taskname": "示例剧",
                "account_name": "夸克账号",
                "shareurl": "https://pan.quark.cn/s/private-source",
                "savepath": "/影视/示例剧",
            }],
            "crontab": "0 8 * * *",
            "webui": {"username": "admin"},
        }
        (self.legacy_config / "quark_config.json").write_text(
            json.dumps(config, ensure_ascii=False), encoding="utf-8"
        )
        (self.legacy_config / "credentials.json").write_text(
            json.dumps({"token": "private-engine-token"}), encoding="utf-8"
        )
        if with_db:
            db_path = self.legacy_config / "sync_records.db"
            db = sqlite3.connect(db_path)
            try:
                db.execute("CREATE TABLE users (username TEXT, is_deleted INTEGER DEFAULT 0)")
                for index in range(users):
                    db.execute("INSERT INTO users(username,is_deleted) VALUES (?,0)", (f"user-{index}",))
                db.execute("CREATE TABLE app_config (key TEXT, value TEXT)")
                db.execute("INSERT INTO app_config(key,value) VALUES ('quark_config',?)", (json.dumps(config),))
                db.commit()
            finally:
                db.close()
        (self.legacy_datafiles / "sync-state.json").write_text("private sync state", encoding="utf-8")
        return config

    def test_preview_is_read_only_and_redacts_private_values(self):
        self.write_legacy_config()
        result = self.run_cli("migrate-legacy", "--legacy-root", str(self.legacy), "--data-dir", str(self.target))
        self.assertEqual(result.returncode, 0, result.stderr)
        value = json.loads(result.stdout)
        self.assertEqual(value["status"], "preview")
        self.assertEqual(value["accounts"], 2)
        self.assertEqual(value["tasks"], 1)
        self.assertTrue(value["has_datafiles"])
        self.assertEqual(value["migration_scope"], "engine_files_only")
        self.assertFalse(value["binding_migrated"])
        self.assertNotIn("private-cookie", result.stdout + result.stderr)
        self.assertNotIn("private-token", result.stdout + result.stderr)
        self.assertNotIn("private-source", result.stdout + result.stderr)
        self.assertFalse(self.target.exists())

    def test_apply_copies_config_and_datafiles_but_not_internal_credentials(self):
        self.write_legacy_config()
        result = self.run_cli(
            "migrate-legacy", "--legacy-root", str(self.legacy), "--data-dir", str(self.target), "--apply"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        value = json.loads(result.stdout)
        self.assertEqual(value["status"], "applied")
        self.assertEqual(value["accounts"], 2)
        self.assertEqual(value["tasks"], 1)
        self.assertTrue((self.target / "engine/config/sync_records.db").exists())
        self.assertTrue((self.target / "engine/config/quark_config.json").exists())
        self.assertTrue((self.target / "engine/datafiles/sync-state.json").exists())
        self.assertFalse((self.target / "engine/config/credentials.json").exists())
        self.assertTrue(value["backup_dir"])
        self.assertFalse(value["binding_migrated"])
        report = self.target / "migration-report.json"
        self.assertTrue(report.exists())
        self.assertEqual(json.loads(report.read_text(encoding="utf-8"))["status"], "engine_files_only")
        backup = Path(value["backup_dir"])
        self.assertTrue((backup / "engine/config/sync_records.db").exists())
        self.assertFalse((backup / "engine/config/credentials.json").exists())
        self.assertNotIn("private-token", (backup / "migration-manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(
            (self.legacy_config / "sync_records.db").read_bytes(),
            (self.target / "engine/config/sync_records.db").read_bytes(),
        )

    def test_json_only_source_can_be_migrated(self):
        self.write_legacy_config(with_db=False)
        result = self.run_cli(
            "migrate-legacy", "--legacy-root", str(self.legacy), "--data-dir", str(self.target), "--apply"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        value = json.loads(result.stdout)
        self.assertFalse(value["has_database"])
        self.assertEqual(value["accounts"], 2)
        self.assertEqual(value["tasks"], 1)
        self.assertTrue((self.target / "engine/config/quark_config.json").exists())

    def test_apply_refuses_nonempty_target_without_modifying_it(self):
        self.write_legacy_config()
        existing = self.target / "engine/config"
        existing.mkdir(parents=True)
        marker = existing / "keep.txt"
        marker.write_text("keep", encoding="utf-8")
        result = self.run_cli(
            "migrate-legacy", "--legacy-root", str(self.legacy), "--data-dir", str(self.target), "--apply"
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("目标数据目录已有内容", result.stderr)
        self.assertEqual(marker.read_text(encoding="utf-8"), "keep")
        self.assertFalse((existing / "sync_records.db").exists())

    def test_corrupt_sqlite_is_rejected_without_creating_target(self):
        self.write_legacy_config(with_db=False)
        (self.legacy_config / "sync_records.db").write_bytes(b"not a sqlite database")
        result = self.run_cli(
            "migrate-legacy", "--legacy-root", str(self.legacy), "--data-dir", str(self.target), "--apply"
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("SQLite", result.stderr)
        self.assertFalse(self.target.exists())

    def test_multiple_users_are_rejected_before_copy(self):
        self.write_legacy_config(users=2)
        result = self.run_cli(
            "migrate-legacy", "--legacy-root", str(self.legacy), "--data-dir", str(self.target), "--apply"
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("多个用户", result.stderr)
        self.assertFalse(self.target.exists())

    def test_same_source_and_target_is_rejected(self):
        self.write_legacy_config()
        result = self.run_cli(
            "migrate-legacy", "--legacy-root", str(self.legacy), "--data-dir", str(self.legacy), "--apply"
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("源目录和目标数据目录不能相同", result.stderr)

    def test_sqlite_read_releases_source_file_for_follow_up_operations(self):
        from film_share.legacy_migration import _read_sqlite
        source = self.legacy_config / "sync_records.db"
        db = sqlite3.connect(source)
        try:
            db.execute("CREATE TABLE marker (value TEXT)")
            db.commit()
        finally:
            db.close()
        _read_sqlite(source)
        renamed = source.with_name("sync_records.after-read.db")
        source.replace(renamed)
        self.assertTrue(renamed.exists())


if __name__ == "__main__":
    unittest.main()
