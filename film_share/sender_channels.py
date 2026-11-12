"""Process fixed login commands and periodic checks between message jobs."""
import time
from pathlib import Path

from .xiaohongshu_session import XiaohongshuSessionProbe


class XiaohongshuMonitor:
    INTERVAL = 60

    def __init__(self, config_path, config, client):
        self.path, self.config, self.client = Path(config_path), config, client
        self.channel = config.setdefault('xiaohongshu', {})
        if not isinstance(self.channel, dict):
            raise ValueError('小红书执行端配置必须是对象')
        self.last_check = float('-inf')
        self.pending_result = None

    def _configure_browser(self):
        from .sender_agent import _atomic_json
        self.channel.setdefault('cdp_url', 'http://127.0.0.1:18781')
        self.channel.setdefault('profile_dir', str(self.path.resolve().parent / 'xhs-profile'))
        self.channel.setdefault('url', 'https://www.xiaohongshu.com/')
        _atomic_json(self.path, self.config)

    def _check(self):
        report = XiaohongshuSessionProbe(self.channel).check()
        self.client.xhs_report(report)
        self.last_check = time.monotonic()

    def _ack(self):
        if self.pending_result:
            self.client.xhs_finish(self.pending_result)
            self.pending_result = None

    def tick(self):
        self._ack()
        command = self.client.xhs_command()
        if command:
            result = {'id': command['id'], 'status': 'done'}
            try:
                if command['action'] == 'open_login':
                    self._configure_browser()
                    XiaohongshuSessionProbe(self.channel).open_login()
            except Exception:
                result.update(status='failed', error='browser_error')
            # Retain the result before reporting. A lost acknowledgement only
            # retries the same acknowledgement, never opens another window.
            self.pending_result = result
            self._check()
            self._ack()
        elif time.monotonic() - self.last_check >= self.INTERVAL:
            self._check()
