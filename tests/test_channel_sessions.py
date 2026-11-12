import tempfile
import unittest
from contextlib import closing

from film_share.web_services import WebApp
from film_share.agent_health import AgentBusy


class ChannelSessionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = WebApp(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.app.deliveries.close)
        self.health = self.app.agent_health
        self.health.heartbeat({'instance_id': 'worker-one', 'state': 'idle'})

    def report(self, status='logged_in', calibrated=True, **extra):
        return self.health.perform('worker-one', lambda db: self.app.xiaohongshu.report(
            db, 'worker-one', {'status': status, 'calibrated': calibrated, **extra}))

    def test_no_report_is_unknown_and_does_not_allow_xhs(self):
        self.assertIn('xiaohongshu', self.app.state())
        self.assertEqual(self.app.xiaohongshu.state()['status'], 'not_checked')
        self.assertFalse(self.health.perform('worker-one', self.app.xiaohongshu.can_send))

    def test_logged_in_is_fresh_and_no_private_metadata_is_returned(self):
        self.report()
        state = self.app.state()['xiaohongshu']
        self.assertEqual(state['status'], 'logged_in')
        self.assertTrue(state['calibrated'])
        self.assertIsNotNone(state['checked_at'])
        self.assertNotIn('worker-one', str(state))
        self.assertTrue(self.health.perform('worker-one', self.app.xiaohongshu.can_send))

    def test_first_login_requirement_is_not_logged_in_then_expiry_after_success(self):
        self.report('logged_out')
        self.assertEqual(self.app.xiaohongshu.state()['status'], 'not_logged_in')
        self.report()
        self.report('logged_out')
        self.assertEqual(self.app.xiaohongshu.state()['status'], 'expired')
        self.assertFalse(self.health.perform('worker-one', self.app.xiaohongshu.can_send))

    def test_fresh_heartbeat_does_not_refresh_stale_login_report(self):
        self.report()
        with closing(self.health.connect()) as db, db:
            db.execute('UPDATE xiaohongshu_session SET checked_at=0')
        self.health.heartbeat({'instance_id': 'worker-one', 'state': 'idle'})
        self.assertEqual(self.app.xiaohongshu.state()['status'], 'stale')
        self.assertFalse(self.health.perform('worker-one', self.app.xiaohongshu.can_send))

    def test_offline_and_new_owner_do_not_inherit_ready_status(self):
        self.report()
        self.health.heartbeat({'instance_id': 'worker-one', 'state': 'stopped'})
        self.assertEqual(self.app.xiaohongshu.state()['status'], 'agent_offline')
        self.health.heartbeat({'instance_id': 'worker-two', 'state': 'idle'})
        self.assertEqual(self.app.xiaohongshu.state()['status'], 'not_checked')
        self.assertFalse(self.health.perform('worker-two', self.app.xiaohongshu.can_send))
        with self.assertRaises(AgentBusy):
            self.report()

    def test_login_evidence_does_not_erase_calibration_requirement(self):
        self.report(calibrated=False)
        self.assertEqual(self.app.xiaohongshu.state()['status'], 'logged_in')
        self.assertFalse(self.health.perform('worker-one', self.app.xiaohongshu.can_send))

    def test_report_rejects_page_content_and_unrecognized_fields(self):
        for extra in ({'cookie': 'secret'}, {'message': 'private page'}, {'status': 'invented'}, {'calibrated': 'yes'}):
            payload = {'status': 'logged_in', 'calibrated': True, **extra}
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                self.health.perform('worker-one', lambda db: self.app.xiaohongshu.report(db, 'worker-one', payload))

    def test_fixed_commands_are_deduplicated_claimed_and_acknowledged(self):
        first = self.app.xiaohongshu.request('open_login')
        self.assertEqual(first['id'], self.app.xiaohongshu.request('open_login')['id'])
        command = self.health.perform('worker-one', lambda db: self.app.xiaohongshu.take(db, 'worker-one'))
        self.assertEqual(command['action'], 'open_login')
        self.assertEqual(command, self.health.perform('worker-one', lambda db: self.app.xiaohongshu.take(db, 'worker-one')))
        payload = {'id': first['id'], 'status': 'done'}
        finish = lambda db: self.app.xiaohongshu.finish(db, 'worker-one', payload)
        self.health.perform('worker-one', finish)
        self.health.perform('worker-one', finish)
        self.assertEqual(self.app.xiaohongshu.state()['command']['status'], 'done')
        self.assertIsNone(self.health.perform('worker-one', lambda db: self.app.xiaohongshu.take(db, 'worker-one')))

    def test_commands_reject_arbitrary_actions_and_offline_requests(self):
        with self.assertRaises(ValueError):
            self.app.xiaohongshu.request('powershell')
        self.health.heartbeat({'instance_id': 'worker-one', 'state': 'stopped'})
        with self.assertRaisesRegex(ValueError, '执行端'):
            self.app.xiaohongshu.request('open_login')

    def test_browser_errors_are_separate_from_confirmed_expiry(self):
        self.report()
        for status in ('browser_closed', 'check_error', 'verification_required'):
            self.report(status)
            self.assertEqual(self.app.xiaohongshu.state()['status'], status)
