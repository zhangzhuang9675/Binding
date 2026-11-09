"""Real local sender protocol with an unavailable, fully simulated QQ desktop."""
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from film_share.sender_agent import run
from film_share.sender_transport import OutcomeOutbox
from film_share.web_server import create_server


class SenderQQWindowFailureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        # Isolate the desktop lock and every app/engine configuration from the
        # deployment. The only HTTP target is this fixture's ephemeral port.
        environment = patch.dict(os.environ, {
            'LOCALAPPDATA': str(root / 'local'),
            'BINDING_ENGINE_FILE': '', 'CAS_BASE_URL': '', 'CAS_TOKEN': '',
        })
        environment.start()
        self.addCleanup(environment.stop)
        self.server = create_server('127.0.0.1', 0, root / 'app')
        self.worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.worker.start()
        self.addCleanup(self.close_server)
        app = self.server.app
        group = app.save_group({'channel': 'qq', 'name': 'Fixture group', 'identifier': 'fixture-123'})
        self.job = app.delivery_enqueue({
            'group_ids': [group['id']],
            'message': {'title': 'Fixture update', 'text': 'Isolated test message'},
        })[0]
        self.outbox = root / 'outcomes.sqlite3'
        self.config = root / 'sender.json'
        self.config.write_text(json.dumps({
            'base_url': f'http://127.0.0.1:{self.server.server_port}',
            'token': app.pair_sender_agent()['token'],
            'outbox_path': str(self.outbox),
            'qq_output_dir': str(root / 'evidence'),
        }), encoding='utf-8')

    def close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.worker.join(timeout=5)

    def assert_window_failure_is_reported(self, window_count, expected_error):
        windows = Mock(return_value=[object() for _ in range(window_count)])
        desktop = Mock(return_value=SimpleNamespace(windows=windows))
        clipboard = SimpleNamespace(copy=Mock(), paste=Mock())
        with patch('film_share.qq_desktop.os', SimpleNamespace(name='nt')), \
             patch.dict(sys.modules, {
                 'pywinauto': SimpleNamespace(Desktop=desktop),
                 'pyperclip': clipboard,
             }), \
             patch('film_share.qq_desktop._send_keys') as keys, \
             patch('film_share.qq_desktop.capture_ocr') as capture:
            # run uses the real SenderClient, HTTP lease/claim/report routes,
            # and QQDesktopSender. Only the native desktop boundary is fake.
            self.assertEqual(run(self.config, once=True), 2)
            result = self.server.app.deliveries.get(self.job['id'])
            self.assertEqual(result['status'], 'failed')
            self.assertEqual(result['last_error'], expected_error)
            self.assertEqual(result['attempts'], 1)
            self.assertEqual(OutcomeOutbox(self.outbox).pending(), [])
            desktop.assert_called_once_with(backend='win32')
            windows.assert_called_once_with(title_re='^QQ$', visible_only=True)

            # A fresh automatic poll must leave the reported failure alone;
            # only an explicit targeted retry may attempt a failed task again.
            self.assertEqual(run(self.config, once=True), 0)
            unchanged = self.server.app.deliveries.get(self.job['id'])
            self.assertEqual(unchanged['status'], 'failed')
            self.assertEqual(unchanged['last_error'], expected_error)
            self.assertEqual(unchanged['attempts'], 1)
            self.assertEqual(windows.call_count, 1)
            keys.assert_not_called()
            capture.assert_not_called()
            clipboard.copy.assert_not_called()
            clipboard.paste.assert_not_called()

    def test_missing_qq_is_reported_failed_without_input_or_automatic_retry(self):
        self.assert_window_failure_is_reported(0,
            '未找到已登录且可见的 QQ 主窗口，请打开并登录 QQ 后重试；消息未发送')

    def test_multiple_qq_windows_are_reported_failed_without_input_or_automatic_retry(self):
        self.assert_window_failure_is_reported(2,
            '找到 2 个 QQ 主窗口，无法确定发送窗口；请保留唯一的已登录主窗口后重试；消息未发送')


if __name__ == '__main__':
    unittest.main()
