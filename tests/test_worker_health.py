import tempfile
from contextlib import closing
import sqlite3
import unittest
from unittest.mock import patch

from film_share.worker_health import WorkerHealth
from film_share.web_services import WebApp


class StopAfterWait:
    def __init__(self, halt):
        self.halt = halt

    def wait(self, timeout):
        self.halt.set()

    def clear(self):
        pass


class WorkerHealthTests(unittest.TestCase):
    def test_heartbeat_marks_stale_without_raw_error(self):
        health = WorkerHealth(clock=lambda: 100.0, stale_after=30)
        health.register('followup')
        health.beat('followup', stage='scan', status='running', next_check_at=130.0)
        state = health.state('followup')
        self.assertEqual(state['status'], 'running')
        self.assertEqual(state['stage'], 'scan')
        self.assertEqual(state['next_check_at'], '1970-01-01T00:02:10+00:00')
        health.beat('followup', stage='error', status='error', error=RuntimeError('secret path C:\\private'))
        self.assertEqual(health.state('followup')['error_code'], 'worker_exception')
        self.assertNotIn('private', str(health.state('followup')))
        health.beat('followup', stage='scan', status='running')
        health.clock = lambda: 131.0
        self.assertEqual(health.state('followup')['status'], 'stale')

    def test_startup_is_idle_and_completed_timestamps_are_independent(self):
        health = WorkerHealth(clock=lambda: 100.0)
        health.register('notifications')
        initial = health.state('notifications')
        self.assertEqual(initial['status'], 'idle')
        self.assertIsNone(initial['last_heartbeat_at'])
        health.beat('notifications', stage='poll', status='running', started=True)
        health.beat('notifications', stage='idle', status='idle', completed=True)
        state = health.state('notifications')
        self.assertEqual(state['status'], 'idle')
        self.assertEqual(state['last_started_at'], '1970-01-01T00:01:40+00:00')
        self.assertEqual(state['last_completed_at'], '1970-01-01T00:01:40+00:00')

    def test_database_subclass_is_classified_and_old_error_becomes_stale(self):
        health = WorkerHealth(clock=lambda: 100.0, stale_after=30)
        health.error('followup', sqlite3.OperationalError('private database path'))
        self.assertEqual(health.state('followup')['error_code'], 'worker_database')
        health.clock = lambda: 131.0
        self.assertEqual(health.state('followup')['status'], 'stale')
        self.assertEqual(health.state('followup')['error_code'], 'worker_database')

    def test_failure_in_worker_remains_visible_after_poll(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        app = WebApp(temp.name)
        self.addCleanup(app.deliveries.close)
        for worker, name in ((app.followups, 'followup'), (app.update_notifications, 'notifications')):
            with self.subTest(worker=name):
                worker.credentials = lambda: (_ for _ in ()).throw(KeyError('private credentials'))
                worker.wake = StopAfterWait(worker.halt)
                with self.assertRaises(KeyError):
                    worker.worker()
                state = worker.health.state(name)
                self.assertEqual(state['status'], 'error')
                self.assertEqual(state['error_code'], 'worker_exception')
                self.assertIsNone(state['next_check_at'])
                self.assertNotIn('private credentials', str(state))

    def test_per_item_error_is_not_replaced_by_idle_at_end_of_poll(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        app = WebApp(temp.name)
        self.addCleanup(app.deliveries.close)
        for worker, name in ((app.followups, 'followup'), (app.update_notifications, 'notifications')):
            worker.credentials = lambda: ('http://fixture', 'fixture')
            worker.wake = StopAfterWait(worker.halt)
        with closing(app.followups.connect()) as db, db:
            db.execute("INSERT INTO followups(service,account,path,work_key,status,payload) VALUES(?, 'q','/fictional','work','active','{}')", (app.followups.service(),))
            db.execute("INSERT INTO update_subscriptions(service,work_key,enabled,group_ids,urls,cursor,announced,status,message) VALUES(?,'work',1,'[]','{}',0,'[]','active','')", (app.followups.service(),))
        with patch.object(app.followups, 'check', side_effect=ValueError('private path')):
            app.followups.worker()
        self.assertEqual(app.followups.health.state('followup')['status'], 'error')
        with patch.object(app.update_notifications.registrations, 'process', side_effect=ValueError('private path')):
            app.update_notifications.worker()
        self.assertEqual(app.update_notifications.health.state('notifications')['status'], 'error')


if __name__ == '__main__':
    unittest.main()
