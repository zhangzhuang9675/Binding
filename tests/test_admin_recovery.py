import contextlib
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from film_share import admin_recovery
from film_share.web_server import password_hash
from film_share.web_store import WebStore


class AdminRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp.name)
        self.path = self.data_dir / "web.sqlite3"
        with WebStore(self.path) as store:
            store.update({"admin_password": password_hash("previous-password"), "sender_token_hash": "preserve-this", "admin_session_version": "old-version"})

    def tearDown(self):
        self.temp.cleanup()

    def settings(self):
        with WebStore(self.path) as store:
            return store.settings()

    def test_reset_replaces_hash_and_revokes_sessions_without_touching_pairing(self):
        admin_recovery.reset_admin_password(self.data_dir, "replacement-password", "replacement-password")
        saved = self.settings()
        digest = saved["admin_password"]
        self.assertEqual(digest, password_hash("replacement-password", digest.split(":", 1)[0]))
        self.assertNotEqual(saved["admin_session_version"], "old-version")
        self.assertEqual(saved["sender_token_hash"], "preserve-this")
        with WebStore(self.path) as store:
            events = list(store.db.execute("SELECT action, detail FROM activity"))
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["action"], "auth")
        self.assertNotIn("replacement-password", events[0]["detail"])

    def test_invalid_or_mismatching_password_leaves_database_unchanged(self):
        before = self.path.read_bytes()
        for first, second in (("short", "short"), ("x" * 201, "x" * 201), ("replacement-password", "different-password")):
            with self.subTest(length=len(first)), self.assertRaises(ValueError):
                admin_recovery.reset_admin_password(self.data_dir, first, second)
        self.assertEqual(self.path.read_bytes(), before)

    def test_missing_database_is_not_created(self):
        missing = self.data_dir / "wrong-data-dir"
        with self.assertRaises(ValueError):
            admin_recovery.reset_admin_password(missing, "replacement-password", "replacement-password")
        self.assertFalse(missing.exists())

    def test_uninitialized_admin_cannot_be_reset(self):
        with WebStore(self.path) as store:
            store.db.execute("DELETE FROM settings WHERE key='admin_password'")
            store.db.commit()
        with self.assertRaises(ValueError):
            admin_recovery.reset_admin_password(self.data_dir, "replacement-password", "replacement-password")
        self.assertNotIn("admin_password", self.settings())

    def test_revision_failure_rolls_back_password_change(self):
        before = self.settings()
        with contextlib.closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TRIGGER fail_revision BEFORE UPDATE ON settings WHEN NEW.key='admin_session_version' BEGIN SELECT RAISE(ABORT, 'test rollback'); END")
        with self.assertRaises(sqlite3.Error):
            admin_recovery.reset_admin_password(self.data_dir, "replacement-password", "replacement-password")
        self.assertEqual(self.settings(), before)

    def test_cli_uses_two_hidden_prompts_and_prints_no_password_or_hash(self):
        output = io.StringIO()
        with patch("getpass.getpass", side_effect=["replacement-password", "replacement-password"]) as prompt, contextlib.redirect_stdout(output):
            result = admin_recovery.main(["--data-dir", str(self.data_dir)])
        self.assertEqual(result, 0)
        self.assertEqual(prompt.call_count, 2)
        self.assertTrue(json.loads(output.getvalue())["changed"])
        self.assertNotIn("replacement-password", output.getvalue())
        self.assertNotIn(self.settings()["admin_password"], output.getvalue())

    def test_cli_refuses_getpass_fallback_that_would_echo_password(self):
        import getpass
        import warnings

        def fallback(_prompt):
            warnings.warn("echo would be enabled", getpass.GetPassWarning)
            return "replacement-password"

        before = self.settings()
        error = io.StringIO()
        with patch("getpass.getpass", side_effect=fallback), contextlib.redirect_stderr(error):
            result = admin_recovery.main(["--data-dir", str(self.data_dir)])
        self.assertEqual(result, 2)
        self.assertEqual(self.settings(), before)
        self.assertNotIn("replacement-password", error.getvalue())

    def test_cli_cancellation_keeps_existing_password(self):
        before = self.settings()
        with patch("getpass.getpass", side_effect=EOFError), contextlib.redirect_stderr(io.StringIO()):
            result = admin_recovery.main(["--data-dir", str(self.data_dir)])
        self.assertEqual(result, 130)
        self.assertEqual(self.settings(), before)


if __name__ == "__main__":
    unittest.main()
