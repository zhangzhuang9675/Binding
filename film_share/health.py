"""Small local readiness probes; never contact a drive or expose business data."""
import sqlite3
from contextlib import closing
from pathlib import Path


def readiness(app, static_dir):
    database = True
    for path in (app.web_path, app.core_path):
        try:
            uri = Path(path).resolve().as_uri() + '?mode=ro'
            with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
                db.execute('SELECT 1 FROM sqlite_master LIMIT 1').fetchone()
        except (OSError, sqlite3.Error):
            database = False
    components = {'database': database, 'frontend': (Path(static_dir) / 'index.html').is_file()}
    return {'ok': all(components.values()), 'components': components}
