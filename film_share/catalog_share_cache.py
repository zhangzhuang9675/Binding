"""Persistent, short-lived catalog previews; explicit copying always verifies live."""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
import threading
import time

from .own_shares import _share_key


class CatalogShareCache:
    TTL = 300
    MAX_ROWS = 10000

    def __init__(self, path, *, clock=None):
        self.path = str(path)
        self.clock = clock or time.time
        # A fixed stripe count bounds memory even when many directory IDs arrive.
        self._locks = tuple(threading.RLock() for _ in range(32))
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            db.execute('''CREATE TABLE IF NOT EXISTS catalog_share_cache (
                key TEXT PRIMARY KEY, checked_at REAL NOT NULL, payload TEXT NOT NULL)''')

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    def guard(self, target):
        digest = hashlib.sha256(json.dumps(target, ensure_ascii=False, separators=(',', ':')).encode()).digest()
        return self._locks[digest[0] % len(self._locks)]

    @staticmethod
    def key(service, drive, account, fingerprint, folder_id, path):
        if not isinstance(fingerprint, str) or not re.fullmatch('[a-f0-9]{64}', fingerprint):
            return None
        return hashlib.sha256(json.dumps([service, drive, account, fingerprint, folder_id, path],
                                        ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()

    @staticmethod
    def _clean(value, drive):
        if (not isinstance(value, dict) or value.get('state') != 'verified'
                or value.get('permanent') is not True):
            return None
        url = value.get('url')
        if not isinstance(url, str) or len(url) > 4000:
            return None
        key = _share_key(url)
        if not key or key[0] != {'baidu': 'pan.baidu.com', 'quark': 'pan.quark.cn'}.get(drive):
            return None
        checked = value.get('verified_at')
        if not isinstance(checked, str) or len(checked) > 64:
            return None
        try:
            date = datetime.fromisoformat(checked)
            if date.tzinfo is None or not math.isfinite(date.timestamp()):
                return None
        except (ValueError, OverflowError, OSError):
            return None
        reason = value.get('reason', '已核实自己网盘中此目录的永久分享')
        if not isinstance(reason, str) or len(reason) > 1000:
            return None
        return {'state': 'verified', 'permanent': True, 'url': url,
                'verified_at': checked, 'reason': reason}

    def get(self, key, drive):
        if key is None:
            return None
        with closing(self.connect()) as db:
            row = db.execute('SELECT checked_at,payload FROM catalog_share_cache WHERE key=?', (key,)).fetchone()
        if not row:
            return None
        now, checked = self.clock(), row[0]
        try:
            result = self._clean(json.loads(row[1]), drive)
            valid = (type(checked) in (float, int) and math.isfinite(checked)
                     and 0 <= now - checked < self.TTL and result is not None
                     and 0 <= checked - datetime.fromisoformat(result['verified_at']).timestamp() < 1.01)
        except (TypeError, ValueError, OverflowError, OSError):
            result, valid = None, False
        if not valid:
            self.discard(key)
            return None
        return {**result, 'cached': True}

    def put(self, key, drive, result):
        if key is None or (value := self._clean(result, drive)) is None:
            return
        now = self.clock()
        if not isinstance(now, (int, float)) or not math.isfinite(now):
            return
        value['verified_at'] = datetime.fromtimestamp(now, timezone.utc).isoformat(timespec='seconds')
        with closing(self.connect()) as db, db:
            db.execute('DELETE FROM catalog_share_cache WHERE checked_at<=? OR checked_at>?', (now-self.TTL, now))
            db.execute('INSERT OR REPLACE INTO catalog_share_cache VALUES (?,?,?)',
                       (key, now, json.dumps(value, ensure_ascii=False, separators=(',', ':'))))
            db.execute('''DELETE FROM catalog_share_cache WHERE key IN (
                SELECT key FROM catalog_share_cache ORDER BY checked_at DESC,key LIMIT -1 OFFSET ?)''', (self.MAX_ROWS,))

    def discard(self, key):
        if key is not None:
            with closing(self.connect()) as db, db:
                db.execute('DELETE FROM catalog_share_cache WHERE key=?', (key,))
