"""Display-only formal-title projections across follow-up and notification views."""
import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from film_share.delivery_queue import DeliveryQueue
from film_share.followup import Followups
from film_share.remote_library import service_identity
from film_share.update_notifications import UpdateNotifications


def payload(title='旧片名', work_key='work-1', drive='quark', account='q', path='/影视/旧片名'):
    return {
        'resource': {'title': title}, 'title': title, 'year': 2026, 'season': 1,
        'work_key': work_key, 'drive': drive, 'account': account, 'path': path,
        'task': {'taskname': work_key, 'account_name': account, 'savepath': path},
        'series_completed': False, 'total_episodes': 24, 'episodes': [1],
        'missing_episodes': [2], 'baseline': None, 'pending': None,
        'attempts': [], 'managed_pattern': False, 'message': '等待核对',
        'last_checked': None,
    }


class TitleModuleViewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'web.sqlite3'
        self.base = 'http://title-view-fixture'
        self.token = 'title-view-token'
        self.service = service_identity(self.base, self.token)
        self.calls = []

    def credentials(self):
        return self.base, self.token

    def resolve(self, service, work_key, fallback, drives, db):
        self.calls.append((service, work_key, fallback, drives))
        return '当前正式片名'

    def error_resolve(self, service, work_key, fallback, drives, db):
        self.calls.append((service, work_key, fallback, drives))
        raise ValueError('正式片名存在冲突')

    def add_followup(self, followups, service, identifier, *, status='active', work='work-1', title='旧片名', drive='quark', account='q'):
        row = payload(title=title, work_key=work, drive=drive, account=account,
                      path=f'/影视/{title}')
        with closing(followups.connect()) as db, db:
            db.execute('INSERT INTO followups(id,service,account,path,work_key,status,payload) VALUES (?,?,?,?,?,?,?)',
                       (identifier, service, account, row['path'], work, status,
                        json.dumps(row, ensure_ascii=False, sort_keys=True)))
        return row

    def add_event(self, followups, service, identifier, title='旧片名'):
        with closing(followups.connect()) as db, db:
            db.execute('INSERT INTO followup_events(id,service,followup_id,kind,title,detail) VALUES (?,?,?,?,?,?)',
                       (identifier, service, identifier, 'update', title,
                        json.dumps({'drive': 'quark', 'account': 'q', 'episodes': [2]}, ensure_ascii=False)))

    def test_followup_current_name_is_projected_once_and_service_isolated(self):
        followups = Followups(self.path, self.credentials, None, title_resolver=self.resolve)
        self.add_followup(followups, self.service, 1)
        self.add_followup(followups, self.service, 4, work='work-1', title='旧片名', drive='baidu', account='b')
        other = service_identity('http://other', 'other-token')
        self.add_followup(followups, other, 2, title='其他服务旧名')
        self.add_event(followups, self.service, 1)

        state = followups.state()
        self.assertEqual(len(state['active']), 2)
        self.assertEqual(state['active'][0]['title'], '当前正式片名')
        self.assertEqual(state['active'][0]['snapshot_title'], '旧片名')
        self.assertEqual(state['events'][0]['title'], '旧片名')
        self.assertEqual(state['events'][0]['current_title'], '当前正式片名')
        self.assertEqual([call[1] for call in self.calls], ['work-1'])

    def test_completed_view_and_title_error_do_not_mutate_task_or_event_snapshots(self):
        followups = Followups(self.path, self.credentials, None, title_resolver=self.error_resolve)
        original = self.add_followup(followups, self.service, 3, status='completed')
        self.add_event(followups, self.service, 3)
        with closing(followups.connect()) as db:
            before_payload = db.execute('SELECT payload FROM followups WHERE id=3').fetchone()[0]
            before_event = db.execute('SELECT title,detail FROM followup_events WHERE id=3').fetchone()

        state = followups.state()
        self.assertEqual(state['completed'][0]['title'], '旧片名')
        self.assertEqual(state['completed'][0]['snapshot_title'], '旧片名')
        self.assertEqual(state['completed'][0]['title_error'], '正式片名存在冲突')
        self.assertEqual(state['events'][0]['title'], '旧片名')
        self.assertEqual(state['events'][0]['current_title'], '旧片名')
        self.assertEqual(state['events'][0]['title_error'], '正式片名存在冲突')
        with closing(followups.connect()) as db:
            after_payload = db.execute('SELECT payload FROM followups WHERE id=3').fetchone()[0]
            after_event = db.execute('SELECT title,detail FROM followup_events WHERE id=3').fetchone()
        self.assertEqual(before_payload, after_payload)
        self.assertEqual(tuple(before_event), tuple(after_event))
        self.assertEqual(original['task']['taskname'], json.loads(after_payload)['task']['taskname'])

    def test_notification_batch_exposes_current_title_without_rewriting_queued_body(self):
        followups = Followups(self.path, self.credentials, None)
        self.add_followup(followups, self.service, 5)
        queue = DeliveryQueue(self.path)
        self.addCleanup(queue.close)
        notifications = UpdateNotifications(self.path, self.credentials, followups, queue,
                                             lambda *_: {'drives': []}, title_resolver=self.resolve)
        old_body = '《旧片名》更新通知\n历史消息'
        queued = queue.enqueue([{'id': 1, 'channel': 'qq', 'name': '测试群', 'identifier': '123', 'enabled': True}],
                               {'title': '旧片名', 'text': old_body}, 'display-only')[0]
        with closing(notifications.connect()) as db, db:
            batch_id = db.execute('INSERT INTO update_batches(service,work_key,title,episodes,status,text) VALUES (?,?,?,?,?,?)',
                                  (self.service, 'work-1', '旧片名', '[2]', 'queued', old_body)).lastrowid
            db.execute('INSERT INTO update_batch_jobs(batch_id,job_id) VALUES (?,?)', (batch_id, queued['id']))
            db.execute('INSERT INTO update_subscriptions(service,work_key,enabled,group_ids,urls,cursor,announced,status,message,proofs,baseline_pending) VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                       (self.service, 'work-1', 1, '[]', '{}', 0, '[]', 'active', '', '[]', '[]'))
            before = db.execute('SELECT title,text FROM update_batches').fetchone()

        state = notifications.state()
        self.assertEqual(state['works'][0]['title'], '当前正式片名')
        self.assertEqual(state['batches'][0]['title'], '旧片名')
        self.assertEqual(state['batches'][0]['current_title'], '当前正式片名')
        self.assertEqual(state['batches'][0]['text'], old_body)
        self.assertEqual(state['batches'][0]['jobs'][0]['title'], '旧片名')
        self.assertEqual(state['batches'][0]['jobs'][0]['current_title'], '当前正式片名')
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(queue.list(), [queued])
        with closing(notifications.connect()) as db:
            after = db.execute('SELECT title,text FROM update_batches').fetchone()
        self.assertEqual(tuple(before), tuple(after))

    def test_notification_batch_without_work_keeps_original_title(self):
        followups = Followups(self.path, self.credentials, None)
        queue = DeliveryQueue(self.path)
        self.addCleanup(queue.close)
        notifications = UpdateNotifications(self.path, self.credentials, followups, queue,
                                             lambda *_: {'drives': []}, title_resolver=self.resolve)
        with closing(notifications.connect()) as db, db:
            db.execute('INSERT INTO update_batches(service,work_key,title,episodes,status,text) VALUES (?,?,?,?,?,?)',
                       (self.service, 'missing-work', '历史片名', '[1]', 'queued', '历史正文'))
        state = notifications.state()
        self.assertEqual(state['batches'][0]['current_title'], '历史片名')
        self.assertEqual(self.calls, [])


if __name__ == '__main__':
    unittest.main()
