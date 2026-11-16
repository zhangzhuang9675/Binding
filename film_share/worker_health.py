"""Thread-safe, in-memory health records for Binding background workers.

Worker health is deliberately process local.  It describes the worker that is
currently attached to this web process and never becomes a second queue or a
database lease.  Error details are reduced to fixed public codes before they
can reach a diagnostic response.
"""

from datetime import datetime, timezone
import threading
import time
import sqlite3

from .cas_client import CasError, UnknownOutcome


def error_code(error):
    """Return a stable public error category without retaining exception text."""
    if error is None:
        return None
    for category, code in ((sqlite3.Error, 'worker_database'),
                           (UnknownOutcome, 'engine_result_unknown'),
                           (CasError, 'engine_rejected'),
                           (TimeoutError, 'worker_timeout'),
                           (OSError, 'worker_connection'),
                           (ValueError, 'worker_input')):
        if isinstance(error, category):
            return code
    return 'worker_exception'


def _timestamp(value):
    if value is None:
        return None
    return datetime.fromtimestamp(float(value), timezone.utc).isoformat(timespec='seconds')


class WorkerHealth:
    """An isolated health registry suitable for a small number of workers."""

    def __init__(self, *, clock=None, stale_after=180):
        self.clock = clock or time.time
        self.stale_after = max(1, int(stale_after))
        self._lock = threading.RLock()
        self._workers = {}

    def register(self, name, *, stale_after=None):
        if not isinstance(name, str) or not name or len(name) > 64:
            raise ValueError('worker name is invalid')
        with self._lock:
            if name not in self._workers:
                self._workers[name] = {
                    'name': name, 'status': 'idle', 'stage': 'idle',
                    'last_heartbeat': None, 'last_started': None,
                    'last_completed': None, 'next_check': None,
                    'error_code': None,
                    'stale_after': max(1, int(stale_after or self.stale_after)),
                }
            elif stale_after is not None:
                self._workers[name]['stale_after'] = max(1, int(stale_after))
        return self.state(name)

    def beat(self, name, *, stage='idle', status='idle', next_check_at=None,
             started=False, completed=False, error=None):
        if status not in ('unknown', 'idle', 'running', 'error', 'stopped'):
            raise ValueError('worker status is invalid')
        if not isinstance(stage, str) or not stage or len(stage) > 64:
            raise ValueError('worker stage is invalid')
        now = float(self.clock())
        with self._lock:
            if name not in self._workers:
                self.register(name)
            row = self._workers[name]
            row.update(status=status, stage=stage, last_heartbeat=now,
                       next_check=next_check_at, error_code=error_code(error))
            if started:
                row['last_started'] = now
            if completed:
                row['last_completed'] = now
        return self.state(name)

    def error(self, name, exception, *, stage='error', next_check_at=None):
        return self.beat(name, stage=stage, status='error', error=exception,
                         next_check_at=next_check_at)

    def state(self, name=None, *, now=None):
        with self._lock:
            rows = [self._public(row, now=now) for row in self._workers.values()
                    if name is None or row['name'] == name]
        if name is not None:
            return rows[0] if rows else {
                'name': name, 'status': 'unknown', 'stage': 'unknown',
                'last_heartbeat_at': None, 'last_started_at': None,
                'last_completed_at': None, 'next_check_at': None,
                'error_code': 'worker_unregistered',
            }
        return rows

    def _public(self, row, *, now=None):
        current = float(self.clock() if now is None else now)
        heartbeat = row['last_heartbeat']
        status = row['status']
        if heartbeat is not None and status != 'stopped':
            if current - heartbeat > row['stale_after']:
                status = 'stale'
        return {
            'name': row['name'], 'status': status, 'stage': row['stage'],
            'last_heartbeat_at': _timestamp(heartbeat),
            'last_started_at': _timestamp(row['last_started']),
            'last_completed_at': _timestamp(row['last_completed']),
            'next_check_at': _timestamp(row['next_check']),
            'error_code': row['error_code'],
        }

