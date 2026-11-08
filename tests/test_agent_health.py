import http.client
import json
import tempfile
import threading
import unittest
from contextlib import closing

from film_share.web_server import create_server
from film_share.agent_health import AgentBusy


class AgentHealthTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.server = create_server('127.0.0.1', 0, self.temp.name)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.token = self.server.app.pair_sender_agent()['token']

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()

    def request(self, path, payload=None, owner='', token=None):
        headers = {'Content-Type': 'application/json', 'X-Binding-Agent-ID': owner}
        if token is not False:
            headers['Authorization'] = 'Bearer ' + (token or self.token)
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
        conn.request('GET' if payload is None else 'POST', path,
                     None if payload is None else json.dumps(payload), headers)
        response = conn.getresponse()
        result = json.loads(response.read())
        conn.close()
        return response.status, result

    def test_heartbeat_requires_bearer_and_reports_online_without_exposing_owner_or_token(self):
        payload = {'instance_id': 'worker-one', 'state': 'idle', 'job_id': None}
        self.assertEqual(self.request('/api/agent/heartbeat', payload, token=False)[0], 401)
        self.assertEqual(self.request('/api/agent/heartbeat', payload)[0], 200)
        health = self.server.app.state()['sender_agent']
        self.assertTrue(health['online'])
        self.assertEqual(health['state'], 'idle')
        self.assertIsNotNone(health['last_seen_at'])
        self.assertNotIn(self.token, str(health))
        self.assertNotIn('worker-one', str(health))

    def test_second_instance_cannot_recover_or_claim_or_finish_active_sender_job(self):
        app = self.server.app
        group = app.save_group({'channel': 'qq', 'identifier': '123', 'name': '123'})
        job = app.delivery_enqueue({'group_ids': [group['id']], 'message': {'title': 'test', 'text': 'text'}})[0]
        self.assertEqual(self.request('/api/agent/heartbeat', {'instance_id': 'worker-one', 'state': 'idle', 'job_id': None})[0], 200)
        self.assertEqual(self.request('/api/agent/next', owner='worker-one')[0], 200)
        for path, body in [('/api/agent/heartbeat', {'instance_id': 'worker-two', 'state': 'idle', 'job_id': None}),
                           ('/api/agent/recover', {'instance_id': 'worker-two'}),
                           ('/api/agent/finish', {'id': job['id'], 'status': 'sent'})]:
            with self.subTest(path=path):
                self.assertEqual(self.request(path, body, owner='worker-two')[0], 409)
        self.assertEqual(self.request('/api/agent/next', owner='worker-two')[0], 409)
        self.assertEqual(self.request('/api/agent/recover', {})[0], 409)
        self.assertEqual(app.deliveries.get(job['id'])['status'], 'sending')
        self.assertEqual(self.request('/api/agent/finish', {'id': job['id'], 'status': 'sent'}, owner='worker-one')[0], 200)

    def test_expired_lease_is_offline_and_can_be_taken_over_without_requeue(self):
        app = self.server.app
        self.assertEqual(self.request('/api/agent/heartbeat', {'instance_id': 'worker-one', 'state': 'idle', 'job_id': None})[0], 200)
        with closing(app.agent_health.connect()) as db, db:
            db.execute('UPDATE sender_lease SET last_seen=0')
        self.assertFalse(app.state()['sender_agent']['online'])
        self.assertEqual(self.request('/api/agent/heartbeat', {'instance_id': 'worker-two', 'state': 'idle', 'job_id': None})[0], 200)

    def test_malformed_heartbeat_does_not_acquire_lease(self):
        for payload in ({}, {'instance_id': 'worker', 'state': 'sent', 'job_id': None},
                        {'instance_id': 'worker', 'state': 'sending', 'job_id': True},
                        {'instance_id': '', 'state': 'idle', 'job_id': None}):
            with self.subTest(payload=payload):
                self.assertEqual(self.request('/api/agent/heartbeat', payload)[0], 400)
        self.assertFalse(self.server.app.state()['sender_agent']['online'])

    def test_pairing_persist_failure_preserves_previous_token(self):
        def failed(_):
            raise OSError('disk full')
        with self.assertRaises(OSError):
            self.server.app.pair_sender_agent(persist=failed)
        self.assertTrue(self.server.app.sender_agent_authorized(self.token))

    def test_expired_or_missing_lease_cannot_authorize_an_identified_old_worker(self):
        health = self.server.app.agent_health
        with self.assertRaises(AgentBusy):
            health.perform('old-worker', lambda db: self.fail('unacquired lease used'))
        self.assertEqual(health.perform('', lambda db: 'legacy'), 'legacy')
        health.heartbeat({'instance_id': 'old-worker', 'state': 'idle'})
        with closing(health.connect()) as db, db:
            db.execute('UPDATE sender_lease SET last_seen=0')
        for owner in ('old-worker', 'other-worker', ''):
            with self.subTest(owner=owner), self.assertRaises(AgentBusy):
                health.perform(owner, lambda db: self.fail('expired lease used'))

    def test_queue_mutation_holds_lease_transaction_through_takeover(self):
        app = self.server.app
        group = app.save_group({'channel': 'qq', 'identifier': '123', 'name': '123'})
        job = app.delivery_enqueue({'group_ids': [group['id']], 'message': {'title': 'test', 'text': 'text'}})[0]
        health = app.agent_health
        health.heartbeat({'instance_id': 'old-worker', 'state': 'idle'})
        started, completed = threading.Event(), threading.Event()
        errors = []

        def takeover():
            started.set()
            try:
                health.heartbeat({'instance_id': 'new-worker', 'state': 'idle'})
            except Exception as error:
                errors.append(error)
            finally:
                completed.set()

        thread = threading.Thread(target=takeover)

        def claim(db):
            # Simulate TTL expiry after authorization, while the lease and queue
            # are still protected by the same SQLite write transaction.
            db.execute('UPDATE sender_lease SET last_seen=0')
            thread.start()
            self.assertTrue(started.wait(2))
            self.assertFalse(completed.wait(.05))
            return app.deliveries.claim(job['id'], db=db)

        self.assertEqual(health.perform('old-worker', claim)['status'], 'sending')
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        with self.assertRaises(AgentBusy):
            health.perform('old-worker', lambda db: app.deliveries.finish(job['id'], 'sent', db=db))
        self.assertEqual(app.deliveries.get(job['id'])['status'], 'sending')


if __name__ == '__main__':
    unittest.main()
