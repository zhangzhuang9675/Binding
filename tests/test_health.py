import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import sqlite3
from contextlib import closing

from film_share.health import readiness


class HealthTests(unittest.TestCase):
    def test_readiness_checks_only_local_components_and_does_not_create_missing_db(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)
            app = SimpleNamespace(web_path=path / 'web.sqlite3', core_path=path / 'state.sqlite3')
            (path / 'index.html').write_text('ready', encoding='utf-8')
            self.assertEqual(readiness(app, path), {'ok': False, 'components': {'database': False, 'frontend': True}})
            self.assertFalse(app.web_path.exists())
            for item in (app.web_path, app.core_path):
                with closing(sqlite3.connect(item)) as db, db:
                    db.execute('CREATE TABLE ready (id INTEGER)')
            self.assertEqual(readiness(app, path), {'ok': True, 'components': {'database': True, 'frontend': True}})

    def test_errors_are_fixed_codes_with_no_paths_or_exception_details(self):
        app = SimpleNamespace(web_path='private-cookie-path', core_path='private-token-path')
        with patch('film_share.health.sqlite3.connect', side_effect=sqlite3.OperationalError('private-secret')):
            result = readiness(app, 'missing-static')
        self.assertEqual(result, {'ok': False, 'components': {'database': False, 'frontend': False}})
        self.assertNotIn('private', str(result))
