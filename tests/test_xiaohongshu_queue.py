import tempfile
import unittest

from film_share.web_services import WebApp


class XiaohongshuQueueTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = WebApp(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.app.deliveries.close)
        xhs = self.app.save_group({'channel': 'xiaohongshu', 'name': 'Fictional XHS'})
        qq = self.app.save_group({'channel': 'qq', 'name': 'Fictional QQ', 'identifier': 'qq-1'})
        self.xhs, self.qq = self.app.delivery_enqueue({'group_ids': [xhs['id'], qq['id']], 'message': {'title': 'test', 'text': 'fictional'}})

    def test_multiple_targets_survive_worker_recovery_without_replaying_unknown(self):
        group = self.app.save_group({'channel': 'xiaohongshu', 'name': 'Fixture B'})
        second = self.app.delivery_enqueue({'group_ids': [group['id']],
            'message': {'title': 'test', 'text': 'fictional'}})[0]
        health = self.app.agent_health
        health.heartbeat({'instance_id': 'worker', 'state': 'idle'})
        health.perform('worker', lambda db: self.app.xiaohongshu.report(
            db, 'worker', {'status': 'logged_in', 'calibrated': True}))
        def claim():
            return health.perform('worker', lambda db: self.app.deliveries.claim_next(
                db=db, can_claim=self.app.allow_delivery_job))
        self.assertEqual(claim()['id'], self.xhs['id'])
        self.app.delivery_recover('worker')
        for target in (self.qq, second):
            job = claim()
            self.assertEqual((job['id'], job['target_name']), (target['id'], target['target_name']))
            self.app.delivery_finish({'id': job['id'], 'status': 'sent'}, owner='worker')
        self.assertIsNone(claim())
        self.assertEqual(self.app.deliveries.get(self.xhs['id'])['status'], 'unknown')

    def test_paused_xhs_stays_pending_and_does_not_block_qq(self):
        claimed = self.app.delivery_claim({'id': self.xhs['id']})
        self.assertIsNone(claimed)
        self.assertEqual(self.app.deliveries.get(self.xhs['id'])['attempts'], 0)
        self.assertEqual(self.app.delivery_claim({'id': self.qq['id']})['status'], 'sending')

    def test_new_login_resumes_same_pending_job_and_unknown_is_not_replayed(self):
        health = self.app.agent_health
        health.heartbeat({'instance_id': 'worker', 'state': 'idle'})
        health.perform('worker', lambda db: self.app.xiaohongshu.report(db, 'worker', {'status': 'logged_in', 'calibrated': True}))
        job = health.perform('worker', lambda db: self.app.deliveries.claim(self.xhs['id'], db=db, can_claim=self.app.xiaohongshu.allow_job))
        self.assertEqual(job['id'], self.xhs['id'])
        self.app.delivery_finish({'id': job['id'], 'status': 'unknown', 'error': 'check group'}, owner='worker')
        self.assertEqual(self.app.deliveries.get(job['id'])['status'], 'unknown')
        self.assertEqual(health.perform('worker', lambda db: self.app.deliveries.claim_next(db=db, can_claim=self.app.xiaohongshu.allow_job))['id'], self.qq['id'])
        self.assertIsNone(health.perform('worker', lambda db: self.app.deliveries.claim_next(db=db, can_claim=self.app.xiaohongshu.allow_job)))

    def test_next_claim_skips_xhs_without_incrementing_attempts(self):
        job = self.app.agent_health.perform('', lambda db: self.app.deliveries.claim_next(db=db, can_claim=self.app.xiaohongshu.allow_job))
        self.assertEqual(job['id'], self.qq['id'])
        self.assertEqual(self.app.deliveries.get(self.xhs['id'])['status'], 'pending')
        self.assertEqual(self.app.deliveries.get(self.xhs['id'])['attempts'], 0)
