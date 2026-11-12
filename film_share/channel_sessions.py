"""Sanitized desktop XHS session reports and fixed, lease-bound commands."""
import time
from contextlib import closing
from datetime import datetime, timezone


MESSAGES = {
    'agent_offline': '执行端离线，请在部署电脑启动已配对的 Windows 执行端',
    'not_checked': '等待执行端首次检查小红书登录状态',
    'not_configured': '尚未连接小红书，请点击登录打开专用浏览器',
    'not_logged_in': '尚未登录，请在专用浏览器中完成登录',
    'expired': '小红书登录失效，请重新登录；待发任务已保留',
    'logged_in': '小红书已登录，登录状态可复用',
    'browser_closed': '专用浏览器未连接，请点击登录打开；这不代表账号失效',
    'check_error': '暂时无法检测，请检查小红书页面、网络或页面结构',
    'verification_required': '小红书需要验证，请在专用浏览器中完成验证',
    'stale': '登录检查已超时，等待执行端重新检查',
}
REPORT_STATUSES = {'not_configured', 'logged_in', 'logged_out', 'browser_closed', 'check_error', 'verification_required'}
COMMAND_ERRORS = {'', 'browser_error', 'interrupted', 'expired'}


def _iso(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc).isoformat(timespec='seconds') if stamp is not None else None


class XiaohongshuSessions:
    TTL = 150
    COMMAND_TTL = 120

    def __init__(self, path, health):
        self.health = health
        with closing(health.connect()) as db, db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS xiaohongshu_session (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                    instance_id TEXT NOT NULL, status TEXT NOT NULL,
                    calibrated INTEGER NOT NULL, checked_at REAL NOT NULL,
                    last_logged_in_at REAL);
                CREATE TABLE IF NOT EXISTS xiaohongshu_commands (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, action TEXT NOT NULL,
                    status TEXT NOT NULL, instance_id TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL, updated_at REAL NOT NULL,
                    error TEXT NOT NULL DEFAULT '');
            ''')

    def report(self, db, owner, payload):
        self.health._assert_owner(db, owner)
        if not owner or not isinstance(payload, dict) or set(payload) != {'status', 'calibrated'}:
            raise ValueError('小红书状态报告格式不正确')
        status, calibrated = payload['status'], payload['calibrated']
        if status not in REPORT_STATUSES or type(calibrated) is not bool:
            raise ValueError('小红书状态报告格式不正确')
        now = time.time()
        last = db.execute('SELECT last_logged_in_at FROM xiaohongshu_session WHERE singleton=1').fetchone()
        last_login = now if status == 'logged_in' else (last[0] if last else None)
        db.execute('''INSERT INTO xiaohongshu_session VALUES (1,?,?,?,?,?)
            ON CONFLICT(singleton) DO UPDATE SET instance_id=excluded.instance_id,
            status=excluded.status, calibrated=excluded.calibrated, checked_at=excluded.checked_at,
            last_logged_in_at=excluded.last_logged_in_at''', (owner, status, int(calibrated), now, last_login))
        return {'ok': True}

    def _state(self, db):
        now = time.time()
        lease = db.execute('SELECT * FROM sender_lease WHERE singleton=1').fetchone()
        row = db.execute('SELECT * FROM xiaohongshu_session WHERE singleton=1').fetchone()
        status = 'not_checked'
        if not lease or lease['last_seen'] <= now - self.health.TTL:
            status = 'agent_offline'
        elif row and row['instance_id'] == lease['instance_id']:
            status = 'stale' if row['checked_at'] <= now - self.TTL else row['status']
            if status == 'logged_out':
                status = 'expired' if row['last_logged_in_at'] is not None else 'not_logged_in'
        command = db.execute('SELECT * FROM xiaohongshu_commands ORDER BY id DESC LIMIT 1').fetchone()
        public_command = None
        if command:
            command_status = command['status']
            error = command['error']
            if command_status in ('pending', 'taken') and command['created_at'] <= now - self.COMMAND_TTL:
                command_status, error = 'failed', 'expired'
            public_command = {'id': command['id'], 'action': command['action'], 'status': command_status, 'error': error}
        calibrated = bool(row and row['calibrated'] and lease and row['instance_id'] == lease['instance_id'])
        return {'status': status, 'message': MESSAGES[status], 'calibrated': calibrated,
                'ready': status == 'logged_in' and calibrated,
                'checked_at': _iso(row['checked_at']) if row else None,
                'last_logged_in_at': _iso(row['last_logged_in_at']) if row else None,
                'check_interval_seconds': 60, 'command': public_command}

    def state(self):
        with closing(self.health.connect()) as db:
            return self._state(db)

    def can_send(self, db):
        return self._state(db)['ready']

    def allow_job(self, db, job):
        return job['target_channel'] != 'xiaohongshu' or self.can_send(db)

    def request(self, action, payload=None):
        if action not in ('open_login', 'check') or payload not in (None, {}):
            raise ValueError('小红书只支持登录或检测，不接受其他参数')
        now = time.time()
        with closing(self.health.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            if self._state(db)['status'] == 'agent_offline':
                raise ValueError(MESSAGES['agent_offline'])
            active = db.execute('''SELECT id,action,status FROM xiaohongshu_commands
                WHERE action=? AND status IN ('pending','taken') AND created_at>? ORDER BY id LIMIT 1''',
                (action, now - self.COMMAND_TTL)).fetchone()
            if active:
                return dict(active)
            command_id = db.execute('''INSERT INTO xiaohongshu_commands
                (action,status,created_at,updated_at) VALUES (?,'pending',?,?)''', (action, now, now)).lastrowid
            return {'id': command_id, 'action': action, 'status': 'pending'}

    def take(self, db, owner):
        self.health._assert_owner(db, owner)
        if not owner:
            raise ValueError('登录命令需要已配对执行端的有效会话')
        now = time.time()
        db.execute("UPDATE xiaohongshu_commands SET status='failed',error='expired',updated_at=? WHERE status IN ('pending','taken') AND created_at<=?", (now, now - self.COMMAND_TTL))
        db.execute("UPDATE xiaohongshu_commands SET status='failed',error='interrupted',updated_at=? WHERE status='taken' AND instance_id<>?", (now, owner))
        # These two fixed actions are idempotent. Re-deliver to the same
        # owner if the first claim response was lost before local execution.
        taken = db.execute("SELECT id,action FROM xiaohongshu_commands WHERE status='taken' AND instance_id=? ORDER BY id LIMIT 1", (owner,)).fetchone()
        if taken:
            return dict(taken)
        row = db.execute("SELECT id,action FROM xiaohongshu_commands WHERE status='pending' ORDER BY id LIMIT 1").fetchone()
        if not row:
            return None
        db.execute("UPDATE xiaohongshu_commands SET status='taken',instance_id=?,updated_at=? WHERE id=?", (owner, now, row['id']))
        return dict(row)

    def finish(self, db, owner, payload):
        self.health._assert_owner(db, owner)
        if not isinstance(payload, dict) or set(payload) - {'id', 'status', 'error'}:
            raise ValueError('小红书命令回报格式不正确')
        command_id, status, error = payload.get('id'), payload.get('status'), payload.get('error', '')
        if type(command_id) is not int or command_id < 1 or status not in ('done', 'failed') or error not in COMMAND_ERRORS:
            raise ValueError('小红书命令回报格式不正确')
        row = db.execute('SELECT * FROM xiaohongshu_commands WHERE id=?', (command_id,)).fetchone()
        if not row or not owner or row['instance_id'] != owner:
            raise ValueError('小红书命令不属于当前执行端')
        if row['status'] != 'taken' and (row['status'], row['error']) != (status, error):
            raise ValueError('小红书命令已经结束')
        db.execute('UPDATE xiaohongshu_commands SET status=?,error=?,updated_at=? WHERE id=?', (status, error, time.time(), command_id))
        return {'ok': True, 'id': command_id}
