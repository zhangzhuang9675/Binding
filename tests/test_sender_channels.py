import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from film_share.sender_transport import SenderTransportError


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'sender.json'
        self.config = {'base_url': 'http://127.0.0.1:18679', 'token': 'fictional-secret'}
        self.path.write_text(json.dumps(self.config), encoding='utf-8')
        self.commands, self.reports, self.finished = [], [], []
        self.time = 100
        self.opens = 0
        test = self
        class Client:
            def xhs_command(self):
                return test.commands.pop(0) if test.commands else None
            def xhs_report(self, report):
                test.reports.append(report)
            def xhs_finish(self, result):
                test.finished.append(result)
        self.client = Client()

    def monitor(self):
        from film_share.sender_channels import XiaohongshuMonitor
        return XiaohongshuMonitor(self.path, self.config, self.client)

    def test_periodic_check_waits_sixty_seconds_and_manual_check_runs_now(self):
        with patch('film_share.sender_channels.time.monotonic', side_effect=lambda: self.time), patch('film_share.sender_channels.XiaohongshuSessionProbe.check', return_value={'status': 'logged_out', 'calibrated': False}):
            monitor = self.monitor()
            monitor.tick()
            self.time += 59
            monitor.tick()
            self.assertEqual(len(self.reports), 1)
            self.time += 1
            monitor.tick()
            self.assertEqual(len(self.reports), 2)
            self.commands.append({'id': 1, 'action': 'check'})
            monitor.tick()
            self.assertEqual(len(self.reports), 3)
            self.assertEqual(self.finished, [{'id': 1, 'status': 'done'}])

    def test_login_persists_browser_config_without_losing_existing_pairing(self):
        self.commands.append({'id': 2, 'action': 'open_login'})
        def opened(_probe):
            self.opens += 1
        with patch('film_share.sender_channels.XiaohongshuSessionProbe.open_login', opened), patch('film_share.sender_channels.XiaohongshuSessionProbe.check', return_value={'status': 'logged_in', 'calibrated': False}):
            self.monitor().tick()
        saved = json.loads(self.path.read_text(encoding='utf-8'))
        self.assertEqual(saved['token'], 'fictional-secret')
        self.assertEqual(saved['xiaohongshu']['cdp_url'], 'http://127.0.0.1:18781')
        self.assertEqual(Path(saved['xiaohongshu']['profile_dir']).name, 'xhs-profile')
        self.assertEqual(self.opens, 1)
        self.assertEqual(self.reports, [{'status': 'logged_in', 'calibrated': False}])

    def test_lost_command_ack_retries_ack_without_reopening_browser(self):
        self.commands.append({'id': 3, 'action': 'open_login'})
        def opened(_probe):
            self.opens += 1
        def failed_once(result):
            self.finished.append(result)
            if len(self.finished) == 1:
                raise SenderTransportError('lost response')
        self.client.xhs_finish = failed_once
        with patch('film_share.sender_channels.XiaohongshuSessionProbe.open_login', opened), patch('film_share.sender_channels.XiaohongshuSessionProbe.check', return_value={'status': 'logged_out', 'calibrated': False}):
            monitor = self.monitor()
            with self.assertRaises(SenderTransportError):
                monitor.tick()
            monitor.tick()
        self.assertEqual(self.opens, 1)
        self.assertEqual([item['id'] for item in self.finished], [3, 3])
