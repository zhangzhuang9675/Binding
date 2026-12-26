"""Local web configuration. Never expose all settings to an API response."""
import json
import sqlite3
from pathlib import Path


WEB_SCHEMA_COMPONENT = 'web_store'
WEB_SCHEMA_VERSION = 23
DEFAULT_ACTIVITY_HISTORY_LIMIT = 5000
DEFAULT_ENGINE_RUN_HISTORY_LIMIT = 1000


class WebStore:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA busy_timeout=10000')
        self.db.execute('PRAGMA foreign_keys=ON')
        if path != ':memory:':
            try:
                self.db.execute('PRAGMA journal_mode=WAL')
            except sqlite3.DatabaseError:
                # Some removable or network filesystems reject WAL. Keep the
                # database usable with the explicit busy timeout above.
                pass
        try:
            future_schema = self._has_future_schema()
        except Exception:
            self.db.close()
            raise
        if future_schema:
            self.db.close()
            raise ValueError('网页数据库版本高于当前程序支持范围')
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS groups (
                id INTEGER PRIMARY KEY, channel TEXT NOT NULL, identifier TEXT NOT NULL,
                name TEXT NOT NULL, enabled INTEGER NOT NULL,
                UNIQUE(channel, identifier)
            );
            CREATE TABLE IF NOT EXISTS activity (
                id INTEGER PRIMARY KEY, created TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
                action TEXT NOT NULL, detail TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS schema_migrations (
                component TEXT NOT NULL,
                version INTEGER NOT NULL,
                applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                PRIMARY KEY(component, version)
            );
            CREATE TABLE IF NOT EXISTS transfer_task_links (
                id INTEGER PRIMARY KEY,
                service TEXT NOT NULL,
                fingerprint TEXT NOT NULL,
                task_key TEXT NOT NULL,
                work_key TEXT NOT NULL,
                resource_id INTEGER NOT NULL,
                drive TEXT NOT NULL,
                account TEXT NOT NULL,
                account_fingerprint TEXT NOT NULL DEFAULT '',
                share_url TEXT NOT NULL,
                save_path TEXT NOT NULL,
                confirmed_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                UNIQUE(service, fingerprint, work_key, resource_id)
            );
            CREATE INDEX IF NOT EXISTS transfer_task_links_work
                ON transfer_task_links(service, work_key);
            CREATE TABLE IF NOT EXISTS integration_repairs (
                id INTEGER PRIMARY KEY,
                kind TEXT NOT NULL,
                service TEXT NOT NULL,
                resource_id INTEGER NOT NULL,
                work_key TEXT NOT NULL,
                payload TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL DEFAULT 'pending_core',
                attempts INTEGER NOT NULL DEFAULT 0,
                last_error TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                UNIQUE(kind, service, resource_id, work_key)
            );
            CREATE INDEX IF NOT EXISTS integration_repairs_work
                ON integration_repairs(service, work_key, status);
        """)
        # Serialize upgrades: multiple request threads may open an old database.
        try:
            unsupported_version = self._run_migrations()
        except Exception:
            self.db.close()
            raise
        if unsupported_version:
            self.db.close()
            raise ValueError('网页数据库版本高于当前程序支持范围')

    def _has_future_schema(self):
        """Reject a newer database before any initialization DDL runs."""
        table = self.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
        ).fetchone()
        if not table:
            return False
        version = self.db.execute(
            'SELECT MAX(version) FROM schema_migrations WHERE component=?',
            (WEB_SCHEMA_COMPONENT,)).fetchone()[0]
        return version is not None and version > WEB_SCHEMA_VERSION

    def _run_migrations(self):
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            future = self.db.execute(
                'SELECT MAX(version) FROM schema_migrations WHERE component=?',
                (WEB_SCHEMA_COMPONENT,)).fetchone()[0]
            unsupported_version = future is not None and future > WEB_SCHEMA_VERSION
            if unsupported_version:
                return True
            self._migrate_legacy_columns()
            applied = {
                row['version'] for row in self.db.execute(
                    'SELECT version FROM schema_migrations WHERE component=?',
                    (WEB_SCHEMA_COMPONENT,))
            }
            for version in range(1, WEB_SCHEMA_VERSION + 1):
                if version in applied:
                    continue
                self._apply_migration(version)
                self.db.execute(
                    'INSERT INTO schema_migrations(component,version) VALUES (?,?)',
                    (WEB_SCHEMA_COMPONENT, version))
        return False

    def _migrate_legacy_columns(self):
        """Bring v1-v4 columns forward before recording their versions."""
        columns = {row['name'] for row in self.db.execute('PRAGMA table_info(groups)')}
        if 'subchannel' not in columns:
            self.db.execute('''CREATE TABLE groups_upgrade (
                id INTEGER PRIMARY KEY AUTOINCREMENT, channel TEXT NOT NULL,
                identifier TEXT NOT NULL, name TEXT NOT NULL, enabled INTEGER NOT NULL,
                subchannel TEXT NOT NULL DEFAULT '', UNIQUE(channel,identifier))''')
            self.db.execute("INSERT INTO groups_upgrade(id,channel,identifier,name,enabled) SELECT id,channel,identifier,name,enabled FROM groups")
            self.db.execute('DROP TABLE groups')
            self.db.execute('ALTER TABLE groups_upgrade RENAME TO groups')
        columns = {row['name'] for row in self.db.execute('PRAGMA table_info(transfer_task_links)')}
        if 'account_fingerprint' not in columns:
            self.db.execute("ALTER TABLE transfer_task_links ADD COLUMN account_fingerprint TEXT NOT NULL DEFAULT ''")

    def _apply_migration(self, version):
        """Apply one additive reliability migration inside the caller transaction."""
        if version <= 4:
            return
        if version == 5:
            self._execute_script('''
                CREATE TABLE IF NOT EXISTS transfer_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    service TEXT NOT NULL, work_key TEXT NOT NULL DEFAULT '',
                    resource_id INTEGER, drive TEXT NOT NULL DEFAULT '',
                    account TEXT NOT NULL DEFAULT '', account_fingerprint TEXT NOT NULL DEFAULT '',
                    operation_key TEXT NOT NULL, task_summary_hash TEXT NOT NULL DEFAULT '',
                    source_url TEXT NOT NULL DEFAULT '', save_path TEXT NOT NULL DEFAULT '',
                    mode TEXT NOT NULL DEFAULT 'once', run_type TEXT NOT NULL DEFAULT 'transfer',
                    action TEXT NOT NULL DEFAULT '', attempt_no INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'queued', stage TEXT NOT NULL DEFAULT 'queued',
                    started_at TEXT, heartbeat_at TEXT, ended_at TEXT,
                    error_code TEXT NOT NULL DEFAULT '', error_message TEXT NOT NULL DEFAULT '',
                    stats TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                    UNIQUE(service, operation_key, attempt_no)
                );
                CREATE UNIQUE INDEX IF NOT EXISTS transfer_runs_operation_key
                    ON transfer_runs(service, operation_key, attempt_no);
                CREATE INDEX IF NOT EXISTS transfer_runs_work
                    ON transfer_runs(service, work_key, created_at);
                CREATE TABLE IF NOT EXISTS transfer_run_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER NOT NULL,
                    stage TEXT NOT NULL, message TEXT NOT NULL DEFAULT '', data TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
                );
                CREATE INDEX IF NOT EXISTS transfer_run_events_run
                    ON transfer_run_events(run_id, id);
            ''')
        elif version == 6:
            self._execute_script('''
                CREATE TABLE IF NOT EXISTS source_link_health (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    service TEXT NOT NULL, followup_id INTEGER NOT NULL,
                    work_key TEXT NOT NULL DEFAULT '', drive TEXT NOT NULL DEFAULT '',
                    account TEXT NOT NULL DEFAULT '', account_fingerprint TEXT NOT NULL DEFAULT '',
                    source_url TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'unknown',
                    last_checked_at TEXT, last_error_code TEXT NOT NULL DEFAULT '',
                    last_error TEXT NOT NULL DEFAULT '', confirmed_progress TEXT NOT NULL DEFAULT '{}',
                    attempts INTEGER NOT NULL DEFAULT 0, next_check_at TEXT,
                    needs_review INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                    UNIQUE(service, followup_id, drive, account)
                );
                CREATE INDEX IF NOT EXISTS source_link_health_work
                    ON source_link_health(service, work_key, status);
                CREATE TABLE IF NOT EXISTS source_repair_attempts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    service TEXT NOT NULL, followup_id INTEGER NOT NULL,
                    work_key TEXT NOT NULL DEFAULT '', drive TEXT NOT NULL DEFAULT '',
                    account TEXT NOT NULL DEFAULT '', account_fingerprint TEXT NOT NULL DEFAULT '',
                    old_task_key TEXT NOT NULL DEFAULT '', old_source_url TEXT NOT NULL DEFAULT '',
                    candidate_resource_id INTEGER, candidate_source_url TEXT NOT NULL DEFAULT '',
                    candidate_task_key TEXT NOT NULL DEFAULT '', candidate_summary TEXT NOT NULL DEFAULT '{}',
                    result TEXT NOT NULL DEFAULT 'pending', failure_code TEXT NOT NULL DEFAULT '',
                    failure_reason TEXT NOT NULL DEFAULT '', attempts INTEGER NOT NULL DEFAULT 0,
                    supersedes_id INTEGER, created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%fZ','now')),
                    verified_at TEXT
                );
                CREATE INDEX IF NOT EXISTS source_repair_attempts_active
                    ON source_repair_attempts(service, followup_id, old_task_key, result);
            ''')
        elif version == 7:
            self._execute_script('''
                CREATE TABLE IF NOT EXISTS destination_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    service TEXT NOT NULL, work_key TEXT NOT NULL DEFAULT '',
                    followup_id INTEGER, drive TEXT NOT NULL DEFAULT '',
                    account TEXT NOT NULL DEFAULT '', account_fingerprint TEXT NOT NULL DEFAULT '',
                    directory_id TEXT NOT NULL DEFAULT '', normalized_path TEXT NOT NULL DEFAULT '',
                    task_key TEXT NOT NULL DEFAULT '', content_hash TEXT NOT NULL DEFAULT '',
                    complete INTEGER NOT NULL DEFAULT 0, entry_count INTEGER NOT NULL DEFAULT 0,
                    total_size INTEGER NOT NULL DEFAULT 0, latest_season INTEGER,
                    latest_episode INTEGER, episode_numbers TEXT NOT NULL DEFAULT '[]',
                    entries_json TEXT NOT NULL DEFAULT '[]', reason TEXT NOT NULL DEFAULT '',
                    run_id INTEGER, observed_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                    UNIQUE(service, work_key, drive, account, account_fingerprint, normalized_path, content_hash)
                );
                CREATE INDEX IF NOT EXISTS destination_snapshots_latest
                    ON destination_snapshots(service, work_key, drive, account, observed_at);
                CREATE TABLE IF NOT EXISTS destination_snapshot_entries (
                    snapshot_id INTEGER NOT NULL, relative_path TEXT NOT NULL,
                    file_id TEXT NOT NULL DEFAULT '', name TEXT NOT NULL DEFAULT '',
                    size INTEGER NOT NULL DEFAULT 0, episode INTEGER, season INTEGER,
                    PRIMARY KEY(snapshot_id, relative_path)
                );
                CREATE INDEX IF NOT EXISTS destination_snapshot_entries_file
                    ON destination_snapshot_entries(snapshot_id, file_id);
            ''')
        elif version == 8:
            self._add_column_if_missing('remote_accounts', 'last_request_at', 'TEXT')
            self._add_column_if_missing('remote_accounts', 'last_success_at', 'TEXT')
            self._add_column_if_missing('remote_accounts', 'backoff_until', 'TEXT')
            self._add_column_if_missing('remote_accounts', 'consecutive_failures', 'INTEGER NOT NULL DEFAULT 0')
            self._add_column_if_missing('remote_accounts', 'last_error_code', "TEXT NOT NULL DEFAULT ''")
            self._add_column_if_missing('remote_queue', 'next_retry_at', 'TEXT')
        elif version == 9:
            self._execute_script('''
                CREATE TABLE IF NOT EXISTS resource_candidates (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    candidate_key TEXT NOT NULL UNIQUE,
                    title TEXT NOT NULL DEFAULT '', url TEXT NOT NULL,
                    source_id TEXT NOT NULL DEFAULT '', source_name TEXT NOT NULL DEFAULT '',
                    poster_url TEXT NOT NULL DEFAULT '', pub_date TEXT NOT NULL DEFAULT '',
                    tags TEXT NOT NULL DEFAULT '[]', cloud_links TEXT NOT NULL DEFAULT '[]',
                    cloud_type TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'new',
                    first_seen_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                    last_seen_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                    CHECK(status IN ('new','ignored'))
                );
                CREATE INDEX IF NOT EXISTS resource_candidates_status
                    ON resource_candidates(status, last_seen_at DESC);
                CREATE INDEX IF NOT EXISTS resource_candidates_source
                    ON resource_candidates(source_id, last_seen_at DESC);
                CREATE TABLE IF NOT EXISTS resource_candidate_evidence (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    candidate_id INTEGER NOT NULL, source_id TEXT NOT NULL DEFAULT '',
                    source_name TEXT NOT NULL DEFAULT '', source_url TEXT NOT NULL DEFAULT '',
                    evidence TEXT NOT NULL DEFAULT '{}',
                    first_seen_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                    last_seen_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                    UNIQUE(candidate_id, source_id, source_url),
                    FOREIGN KEY(candidate_id) REFERENCES resource_candidates(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS resource_candidate_evidence_candidate
                    ON resource_candidate_evidence(candidate_id, last_seen_at DESC);
                CREATE TABLE IF NOT EXISTS resource_source_health (
                    source_id TEXT NOT NULL, config_fingerprint TEXT NOT NULL,
                    source_name TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'unknown',
                    error_code TEXT NOT NULL DEFAULT '', last_success_at TEXT,
                    last_failure_at TEXT, elapsed_ms INTEGER NOT NULL DEFAULT 0,
                    consecutive_failures INTEGER NOT NULL DEFAULT 0,
                    failure_count INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                    PRIMARY KEY(source_id, config_fingerprint)
                );
            ''')

        elif version == 10:
            self._execute_script('''
                CREATE TABLE IF NOT EXISTS auto_selection_control (
                    id INTEGER PRIMARY KEY CHECK(id=1),
                    settings TEXT NOT NULL,
                    revision INTEGER NOT NULL DEFAULT 1,
                    next_run_at TEXT
                );
                CREATE TABLE IF NOT EXISTS auto_selection_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    config_revision INTEGER NOT NULL,
                    trigger TEXT NOT NULL,
                    schedule_key TEXT UNIQUE,
                    day TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'queued',
                    owner_id TEXT NOT NULL DEFAULT '',
                    lease_until TEXT,
                    reason TEXT NOT NULL DEFAULT '',
                    issues TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL,
                    started_at TEXT,
                    ended_at TEXT
                );
                CREATE UNIQUE INDEX IF NOT EXISTS auto_selection_one_active
                    ON auto_selection_runs((1)) WHERE status IN ('queued','running');
                CREATE TABLE IF NOT EXISTS auto_selection_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    provider_key TEXT NOT NULL UNIQUE,
                    title TEXT NOT NULL,
                    media_type TEXT NOT NULL,
                    poster_url TEXT NOT NULL DEFAULT '',
                    provider_url TEXT NOT NULL DEFAULT '',
                    rank INTEGER,
                    status TEXT NOT NULL,
                    reason TEXT NOT NULL DEFAULT '',
                    day TEXT NOT NULL,
                    candidate_ids TEXT NOT NULL DEFAULT '[]',
                    candidates TEXT NOT NULL DEFAULT '[]',
                    drives TEXT NOT NULL DEFAULT '[]',
                    selected_at TEXT,
                    selected_day TEXT,
                    run_id INTEGER,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS auto_selection_items_day
                    ON auto_selection_items(selected_day);
            ''')
        elif version == 11:
            # Older upgrades briefly used (channel, identifier, subchannel),
            # while the application treats channel identifiers as unique.
            # Rebuild the small table so old databases follow the same rule as
            # fresh databases. Any conflicting legacy rows abort atomically.
            self._execute_script('''
                CREATE TABLE groups_unique_upgrade (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    channel TEXT NOT NULL, identifier TEXT NOT NULL,
                    name TEXT NOT NULL, enabled INTEGER NOT NULL,
                    subchannel TEXT NOT NULL DEFAULT '',
                    UNIQUE(channel, identifier)
                );
                INSERT INTO groups_unique_upgrade(id,channel,identifier,name,enabled,subchannel)
                    SELECT id,channel,identifier,name,enabled,subchannel FROM groups;
                DROP TABLE groups;
                ALTER TABLE groups_unique_upgrade RENAME TO groups;
            ''')
        elif version == 12:
            self._execute_script('''
                CREATE TABLE IF NOT EXISTS engine_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_count INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'running',
                    stage TEXT NOT NULL DEFAULT 'queued',
                    error_message TEXT NOT NULL DEFAULT '',
                    log_tail TEXT NOT NULL DEFAULT '',
                    started_at TEXT,
                    ended_at TEXT,
                    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
                );
                CREATE INDEX IF NOT EXISTS engine_runs_recent ON engine_runs(id DESC);
            ''')
        elif version == 13:
            self._add_column_if_missing('engine_runs', 'task_context', "TEXT NOT NULL DEFAULT '[]'")
        elif version == 14:
            self._execute_script('''
                CREATE TABLE IF NOT EXISTS admin_sessions (
                    session_id TEXT PRIMARY KEY,
                    csrf TEXT NOT NULL,
                    expires_at REAL NOT NULL,
                    password_hash TEXT NOT NULL,
                    session_version TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
                );
                CREATE INDEX IF NOT EXISTS admin_sessions_expiry
                    ON admin_sessions(expires_at);
            ''')

        elif version == 15:
            self._execute_script('''
                CREATE TABLE IF NOT EXISTS source_link_checks (
                    cache_key TEXT PRIMARY KEY, status TEXT NOT NULL, checked_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS source_link_health_source
                    ON source_link_health(service, drive, account, account_fingerprint, source_url);
            ''')

        elif version == 16:
            self._execute_script('''
                CREATE TABLE IF NOT EXISTS registration_source_sync (
                    resource_id INTEGER PRIMARY KEY, service TEXT NOT NULL, scope TEXT NOT NULL,
                    resource_version TEXT NOT NULL, checked_at REAL NOT NULL, next_check REAL NOT NULL,
                    observed_at TEXT, progress TEXT NOT NULL
                );
            ''')

        elif version == 17:
            self._execute_script('''
                CREATE TABLE IF NOT EXISTS registration_owned_sync (
                    service TEXT NOT NULL, resource_id INTEGER NOT NULL, drive TEXT NOT NULL,
                    scope TEXT NOT NULL, target TEXT, resource_version TEXT NOT NULL,
                    checked_at REAL NOT NULL, next_check REAL NOT NULL,
                    observed_at TEXT, progress TEXT, PRIMARY KEY(service, resource_id, drive)
                );
            ''')

        elif version == 18:
            self._execute_script('''
                CREATE TABLE IF NOT EXISTS registration_file_transfers (
                    target TEXT NOT NULL, season INTEGER NOT NULL, unit TEXT NOT NULL,
                    number INTEGER NOT NULL, parts INTEGER NOT NULL, confirmed INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(target, season, unit, number, parts)
                );
            ''')

        elif version == 19:
            self._add_column_if_missing('registration_file_transfers', 'attempt_id', "TEXT NOT NULL DEFAULT ''")
            self.db.execute("""UPDATE registration_file_transfers SET attempt_id=lower(hex(randomblob(16)))
                               WHERE confirmed=0 AND attempt_id=''""")
            # Workers already running during an upgrade can still insert with the old column list.
            self.db.execute("""CREATE TRIGGER IF NOT EXISTS assign_transfer_attempt AFTER INSERT ON registration_file_transfers
                               WHEN NEW.confirmed=0 AND NEW.attempt_id='' BEGIN
                               UPDATE registration_file_transfers SET attempt_id=lower(hex(randomblob(16)))
                               WHERE rowid=NEW.rowid; END""")
            self.db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS registration_transfer_attempts
                               ON registration_file_transfers(attempt_id) WHERE attempt_id<>''""")

        elif version == 20:
            self.db.execute('''CREATE TABLE IF NOT EXISTS registration_initial_scans (
                service TEXT NOT NULL, drive TEXT NOT NULL, account TEXT NOT NULL,
                account_fingerprint TEXT NOT NULL, task_uid TEXT NOT NULL,
                PRIMARY KEY(service,task_uid))''')

        elif version == 21:
            self.db.execute('''CREATE TABLE IF NOT EXISTS retired_registration_sources (
                service TEXT NOT NULL, work_key TEXT NOT NULL, drive TEXT NOT NULL, share_url TEXT NOT NULL,
                task_key TEXT NOT NULL, PRIMARY KEY(service,drive,share_url,work_key,task_key))''')

        elif version == 22:
            self.db.execute('''CREATE TABLE IF NOT EXISTS registration_folder_monitors (
                service TEXT NOT NULL, resource_id INTEGER NOT NULL, drive TEXT NOT NULL,
                resource_version TEXT NOT NULL, link_id INTEGER NOT NULL, task_key TEXT NOT NULL,
                fingerprint TEXT NOT NULL, account_fingerprint TEXT NOT NULL, folder_id TEXT NOT NULL,
                PRIMARY KEY(service,resource_id,drive))''')

        elif version == 23:
            # Manual engine runs need a durable operator-facing state beyond
            # success/failed.  Keep these fields additive so old run history
            # remains readable after an upgrade.
            self._add_column_if_missing('engine_runs', 'phase', "TEXT NOT NULL DEFAULT 'preflight'")
            self._add_column_if_missing('engine_runs', 'error_code', "TEXT NOT NULL DEFAULT ''")
            self._add_column_if_missing('engine_runs', 'retryable', "INTEGER NOT NULL DEFAULT 0")
            self._add_column_if_missing('engine_runs', 'next_action', "TEXT NOT NULL DEFAULT ''")
            self._add_column_if_missing('engine_runs', 'task_results', "TEXT NOT NULL DEFAULT '[]'")

    def _add_column_if_missing(self, table, column, definition):
        if not self.db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone():
            return
        columns = {row['name'] for row in self.db.execute(f'PRAGMA table_info({table})')}
        if column not in columns:
            self.db.execute(f'ALTER TABLE {table} ADD COLUMN {column} {definition}')

    def _execute_script(self, script):
        """Execute migration DDL one statement at a time without implicit commits."""
        for statement in script.split(';'):
            statement = statement.strip()
            if statement:
                self.db.execute(statement)

    def schema_versions(self):
        """Return applied web schema versions for diagnostics without private data."""
        return [row['version'] for row in self.db.execute(
            'SELECT version FROM schema_migrations WHERE component=? ORDER BY version',
            (WEB_SCHEMA_COMPONENT,))]

    def settings(self):
        return {row["key"]: json.loads(row["value"]) for row in self.db.execute("SELECT key,value FROM settings")}

    def update(self, values):
        with self.db:
            self.db.executemany("INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                                ((key, json.dumps(value, ensure_ascii=False)) for key, value in values.items()))

    def event(self, action, detail):
        with self.db:
            self.db.execute("INSERT INTO activity(action,detail) VALUES (?,?)", (action, detail))

    def cleanup_history(self, *, activity_limit=DEFAULT_ACTIVITY_HISTORY_LIMIT,
                        engine_run_limit=DEFAULT_ENGINE_RUN_HISTORY_LIMIT):
        """Bound diagnostic history without deleting business evidence."""
        for value in (activity_limit, engine_run_limit):
            if type(value) is not int or value < 1:
                raise ValueError('历史记录上限必须是正整数')
        deleted = {}
        with self.db:
            for table, limit in (('activity', activity_limit), ('engine_runs', engine_run_limit)):
                cursor = self.db.execute(
                    f'''DELETE FROM {table}
                        WHERE id NOT IN (SELECT id FROM {table} ORDER BY id DESC LIMIT ?)''',
                    (limit,))
                deleted[table] = cursor.rowcount
        return deleted

    @staticmethod
    def check_targets(groups, expected):
        current = {str(g['id']): [g['channel'], g['name'], g['identifier'] if g['channel'] == 'qq' else '']
                   for g in groups}
        if not current or expected != current:
            raise ValueError('群目标已变化，请刷新后重新选择，本次操作未生效')

    def groups(self):
        return [{**dict(row), "enabled": bool(row["enabled"])} for row in self.db.execute("SELECT * FROM groups ORDER BY id")]

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.db.close()
