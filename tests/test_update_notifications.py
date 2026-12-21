import copy
import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from film_share.delivery_queue import DeliveryQueue
from film_share.followup import Followups, task_key
from film_share.resources import Resources
from film_share.web_store import WebStore
from tests.test_followup import FakeClient, files

try:
    from film_share.update_notifications import UpdateNotifications
except ImportError:
    UpdateNotifications = None


class UpdateNotificationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'web.sqlite3'
        with WebStore(self.path) as store:
            store.db.execute("INSERT INTO groups(channel,identifier,name,enabled) VALUES ('qq','123','测试群',1)")
            store.db.commit()
        self.resources = Resources(self.path)
        self.resource = self.resources.save({'title':'示例剧','year':2026,'season':1,
            'description':'1080p 连载中 共24集 更新至2集','quark_url':'https://pan.quark.cn/s/old','quark_folder':'原名'})
        self.client = FakeClient()
        self.client.sources[self.client.task['shareurl']]['state'] = 'available'
        self.credentials = lambda: ('http://fixture','fixture')
        self.followups = Followups(self.path,self.credentials,self.resources,client_factory=lambda *_:self.client)
        self.identifier = self.followups.register({'resource_id':self.resource['id'],'task_index':0,
            'task_key':task_key(self.client.tasks[0]),'series_completed':False,'total_episodes':24})['id']
        self.queue = DeliveryQueue(self.path)
        self.addCleanup(self.queue.close)
        self.available = True
        self.proofs = []

    def create(self, channel_ready=None):
        self.assertIsNotNone(UpdateNotifications, '持久更新通知模块尚未实现')
        return UpdateNotifications(self.path,self.credentials,self.followups,self.queue,self.verify,
                                   channel_ready=channel_ready)

    def verify(self, work_key, episodes, subscription):
        self.proofs.append(list(episodes))
        return {'drives':[{'drive':'quark','state':'verified' if self.available else 'waiting_files',
            'episodes':episodes if self.available else [],'url':'https://pan.quark.cn/s/mine' if self.available else '',
            'reason':'已核对自己的目标目录和分享' if self.available else '等待自己的目录更新'}]}

    def configure(self, notices, **changes):
        return notices.configure({'work_key':self.resource['work_key'],'enabled':True,
            'group_ids':[1],'baidu_url':'','quark_url':'',**changes})

    def test_calibrated_xiaohongshu_group_is_valid_notification_target(self):
        with WebStore(self.path) as store:
            store.db.execute("INSERT INTO groups(channel,identifier,name,enabled) VALUES ('xiaohongshu','xhs-1','小红书测试群',1)")
            store.db.commit()
        notices = self.create(channel_ready=lambda channel: channel == 'xiaohongshu')
        result = notices.configure({'work_key': self.resource['work_key'], 'enabled': True,
                                    'group_ids': [2], 'baidu_url': '', 'quark_url': ''})
        self.assertEqual(result, {'saved': True, 'enabled': True})

    def test_stale_opt_in_cannot_redirect_updates(self):
        notices = self.create()
        with self.assertRaisesRegex(ValueError, '群目标已变化'):
            self.configure(notices, expected_targets={'1': ['qq', '测试群', '999']})
        self.assertFalse(notices.state()['subscriptions'])

    def test_baseline_silent_then_verified_update_enqueues_once(self):
        n = self.create()
        self.configure(n)
        n.process()
        self.assertEqual(self.queue.list(), [])
        self.client.snapshot['files'] = files(1,2,3,4)
        n.process()
        jobs = self.queue.list()
        self.assertEqual(len(jobs),1)
        self.assertIn('3',jobs[0]['text'])
        self.assertIn('4',jobs[0]['text'])
        self.assertIn('https://pan.quark.cn/s/mine',jobs[0]['text'])
        self.assertNotIn('/s/old',jobs[0]['text'])
        self.create().process()
        self.assertEqual(len(self.queue.list()),1)

    def test_legacy_update_job_without_revision_proof_is_cancelled(self):
        n = self.create(); self.configure(n); n.process()
        self.client.snapshot['files'] = files(1, 2, 3)
        n.process()
        job = self.queue.list()[0]
        self.queue.db.execute('UPDATE delivery_jobs SET subscription_version=? WHERE id=?', ('', job['id']))
        self.queue.db.commit()
        self.assertFalse(n.allow_job(self.queue.db, self.queue.get(job['id'])))
        self.assertEqual(self.queue.get(job['id'])['status'], 'cancelled')

    def test_subscription_revision_change_during_proof_cannot_enqueue_old_batch(self):
        n = self.create(); self.configure(n); n.process()
        self.available = False
        self.client.snapshot['files'] = files(1, 2, 3)
        n.process()
        self.available = True
        original_verify = n.verified_links

        def verify_then_reconfigure(work_key, episodes, subscription):
            with WebStore(self.path) as store:
                store.db.execute('UPDATE update_subscriptions SET version=version+1 WHERE service=? AND work_key=?',
                                 ('http://fixture', work_key))
                store.db.commit()
            return original_verify(work_key, episodes, subscription)

        n.verified_links = verify_then_reconfigure
        self.assertEqual(n.dispatch('http://fixture', self.resource['work_key']), 0)
        self.assertEqual(self.queue.list(), [])

    def test_waiting_for_real_update_and_share_is_durable(self):
        n = self.create()
        self.configure(n)
        n.process()
        self.available = False
        self.client.snapshot['files'] = files(1,2,3)
        n.process()
        self.assertEqual(self.queue.list(),[])
        self.assertEqual(n.state()['batches'][0]['status'],'waiting_verification')
        self.client.snapshot['files'] = files(1,2,3,4)
        self.create().process()
        self.available = True
        reopened = self.create()
        reopened.process()
        self.assertEqual(len(self.queue.list()),1)
        self.assertEqual(reopened.state()['batches'][0]['episodes'],[3,4])

    def test_account_identity_change_pauses_old_waiting_batch_before_verification(self):
        n = self.create()
        self.configure(n)
        n.process()
        self.available = False
        self.client.snapshot['files'] = files(1, 2, 3)
        n.process()
        self.assertEqual(self.queue.list(), [])
        self.assertEqual(n.state()['batches'][0]['status'], 'waiting_verification')
        self.proofs.clear()

        original_read = self.client.read_data
        self.client.read_data = lambda: {**original_read(), 'accounts': [
            {'name': 'q', 'drive_type': 'quark', 'enabled': True, 'cookie': 'CHANGED'}
        ]}
        n.process()

        self.assertEqual(self.queue.list(), [])
        self.assertEqual(n.state()['batches'][0]['status'], 'waiting_verification')
        self.assertEqual(n.state()['subscriptions'][0]['status'], 'needs_review')
        self.assertEqual(self.proofs, [])

    def test_only_subtitle_or_unknown_file_does_not_notify(self):
        n=self.create(); self.configure(n); n.process()
        self.client.snapshot['files'].append({'fid':'sub','name':'S01E03.srt','path':'S01E03.srt','size':12})
        n.process()
        self.assertEqual(self.queue.list(),[])
        self.assertEqual(self.proofs,[])

    def test_pause_cancels_pending_and_resume_skips_paused_events(self):
        n=self.create(); self.configure(n); n.process()
        self.client.snapshot['files']=files(1,2,3)
        n.process()
        self.configure(n,enabled=False)
        self.assertEqual(self.queue.list()[0]['status'],'cancelled')
        self.client.snapshot['files']=files(1,2,3,4)
        self.followups.check(self.identifier)
        self.configure(n,enabled=True)
        n.process()
        self.assertEqual(len(self.queue.list()),1)
        self.client.snapshot['files']=files(1,2,3,4,5)
        n.process()
        self.assertEqual(len(self.queue.list()),2)
        self.assertEqual(n.state()['batches'][0]['episodes'],[5])

    def test_resume_fresh_scan_does_not_announce_unobserved_paused_updates(self):
        n=self.create(); self.configure(n); n.process()
        self.configure(n,enabled=False)
        # The background follow-up scanner has not observed episode 4 yet.
        self.client.snapshot['files']=files(1,2,3,4)
        self.configure(n,enabled=True)
        n.process()
        self.assertEqual(self.queue.list(),[])
        self.client.snapshot['files']=files(1,2,3,4,5)
        n.process()
        self.assertEqual(n.state()['batches'][0]['episodes'],[5])

    def test_pause_cancels_failed_update_and_prevents_manual_retry(self):
        n=self.create(); self.configure(n); n.process()
        self.client.snapshot['files']=files(1,2,3); n.process()
        job=self.queue.claim(self.queue.list()[0]['id'])
        self.queue.finish(job['id'],'failed','not sent')
        self.configure(n,enabled=False)
        self.assertEqual(self.queue.get(job['id'])['status'],'cancelled')
        with self.assertRaises(ValueError): self.queue.claim(job['id'])

    def test_removing_group_cancels_its_failed_update_only(self):
        with WebStore(self.path) as store:
            store.db.execute("INSERT INTO groups(channel,identifier,name,enabled) VALUES ('qq','456','第二群',1)")
            store.db.commit()
        n=self.create(); self.configure(n,group_ids=[1,2]); n.process()
        self.client.snapshot['files']=files(1,2,3); n.process()
        jobs=self.queue.list()
        for job in jobs:
            self.queue.claim(job['id'])
            self.queue.finish(job['id'],'failed','not sent')
        self.configure(n,group_ids=[2])
        for job in jobs:
            if job['group_id']==1:
                self.assertEqual(self.queue.get(job['id'])['status'],'cancelled')
                with self.assertRaises(ValueError): self.queue.claim(job['id'])
            else:
                self.assertEqual(self.queue.get(job['id'])['status'],'failed')
                self.queue.retry_failed(job['id'])
                self.assertEqual(self.queue.claim(job['id'])['status'],'sending')

    def test_paused_subscription_blocks_retry_of_reconciled_unknown_job(self):
        n=self.create(); self.configure(n); n.process()
        self.client.snapshot['files']=files(1,2,3); n.process()
        job=self.queue.claim(self.queue.list()[0]['id'])
        self.queue.recover_orphans()
        self.configure(n, enabled=False)
        self.queue.reconcile_unknown(job['id'], 'failed')
        self.queue.retry_failed(job['id'])
        self.assertIsNone(self.queue.claim(job['id'], can_claim=n.allow_job))
        self.assertEqual(self.queue.get(job['id'])['status'], 'cancelled')

    def test_removed_group_blocks_retry_of_reconciled_unknown_job(self):
        n=self.create(); self.configure(n); n.process()
        self.client.snapshot['files']=files(1,2,3); n.process()
        job=self.queue.claim(self.queue.list()[0]['id'])
        self.queue.recover_orphans()
        self.configure(n, group_ids=[] , enabled=False)
        self.queue.reconcile_unknown(job['id'], 'failed')
        self.queue.retry_failed(job['id'])
        self.assertIsNone(self.queue.claim(job['id'], can_claim=n.allow_job))
        self.assertEqual(self.queue.get(job['id'])['status'], 'cancelled')

    def test_incomplete_resume_scan_silently_establishes_fresh_baseline_later(self):
        n=self.create(); self.configure(n); n.process()
        self.configure(n,enabled=False)
        self.client.snapshot.update(complete=False,files=files(1,2,3,4))
        self.configure(n,enabled=True)
        n.process()
        self.assertEqual(self.queue.list(),[])
        self.client.snapshot['complete']=True
        n.process()
        self.assertEqual(self.queue.list(),[])
        self.client.snapshot['files']=files(1,2,3,4,5)
        n.process()
        self.assertEqual(n.state()['batches'][0]['episodes'],[5])

    def test_disabled_or_changed_group_cannot_be_claimed(self):
        n=self.create(); self.configure(n); n.process()
        self.client.snapshot['files']=files(1,2,3); n.process()
        with WebStore(self.path) as store:
            store.db.execute('DELETE FROM groups WHERE id=1'); store.db.commit()
        self.assertIsNone(self.queue.claim_next())
        self.assertEqual(self.queue.list()[0]['status'],'cancelled')

    def test_unknown_and_unsupported_target_configuration_rejected(self):
        n=self.create()
        with self.assertRaises(ValueError): self.configure(n,work_key='unknown')
        with WebStore(self.path) as store:
            store.db.execute("UPDATE groups SET channel='xiaohongshu' WHERE id=1"); store.db.commit()
        with self.assertRaises(ValueError): self.configure(n)

    def test_service_change_does_not_process_old_subscription(self):
        n=self.create(); self.configure(n); n.process()
        self.client.snapshot['files']=files(1,2,3)
        self.followups.check(self.identifier)
        n.credentials=lambda:('http://different','fixture')
        n.process()
        self.assertEqual(self.queue.list(),[])

    def test_snapshot_incomplete_does_not_notify(self):
        n=self.create(); self.configure(n); n.process()
        self.client.snapshot.update(complete=False,files=files(1,2,3))
        n.process()
        self.assertEqual(self.queue.list(),[])

    def test_correcting_own_link_retains_pending_update_and_idempotent_save_keeps_jobs(self):
        n=self.create(); self.configure(n); n.process()
        self.available=False
        self.client.snapshot['files']=files(1,2,3)
        n.process()
        self.configure(n,quark_url='https://pan.quark.cn/s/corrected')
        self.assertEqual(n.state()['batches'][0]['status'],'waiting_verification')
        self.available=True
        n.process()
        self.assertEqual(len(self.queue.list()),1)
        self.configure(n,quark_url='https://pan.quark.cn/s/corrected')
        self.assertEqual(self.queue.list()[0]['status'],'pending')

    def test_queue_insert_and_announcement_rollback_together(self):
        n=self.create(); self.configure(n); n.process()
        self.client.snapshot['files']=files(1,2,3)
        original=self.queue.enqueue
        def insert_then_fail(*args,**kwargs):
            original(*args,**kwargs)
            raise RuntimeError('fixture interrupted before commit')
        self.queue.enqueue=insert_then_fail
        n.process()
        self.assertEqual(self.queue.list(),[])
        self.queue.enqueue=original
        self.create().process()
        self.assertEqual(len(self.queue.list()),1)

    def test_two_processors_cannot_enqueue_the_same_batch(self):
        n=self.create(); self.configure(n); n.process()
        self.client.snapshot['files']=files(1,2,3)
        second=self.create()
        original=n.verified_links
        def raced(*args):
            second.process()
            return original(*args)
        n.verified_links=raced
        n.process()
        self.assertEqual(len(self.queue.list()),1)

    def test_dual_drive_same_episode_deduplicates_and_distinct_coverage_is_explicit(self):
        n=self.create(); self.configure(n); n.process()
        self.client.snapshot['files']=files(1,2,3)
        n.verified_links=lambda key,eps,sub:{'drives':[
            {'drive':'baidu','state':'verified','episodes':[3],'url':'https://pan.baidu.com/s/mine'},
            {'drive':'quark','state':'waiting_files','episodes':[],'reason':'夸克尚未保存'}]}
        n.process()
        job=self.queue.list()[0]
        self.assertIn('百度网盘（本次已核实第 3 集）',job['text'])
        self.assertNotIn('夸克网盘',job['text'])
        # Repeated update event from a second disk must not re-announce episode 3.
        with closing(self.followups.connect()) as db,db:
            row=self.followups.row(db.execute('SELECT * FROM followups WHERE id=?',(self.identifier,)).fetchone())
            self.followups.event(db,self.followups.service(),self.identifier,'update',row,{'episodes':[3],'files':[]})
        n.process()
        self.assertEqual(len(self.queue.list()),1)

    def add_second_baseline(self, episodes, update_first=None):
        service=self.followups.service()
        with closing(self.followups.connect()) as db,db:
            original=db.execute('SELECT * FROM followups WHERE id=?',(self.identifier,)).fetchone()
            row=self.followups.row(original)
            second={**row,'account':'baidu','drive':'baidu','path':'/second','baseline':None,'episodes':[]}
            identifier=db.execute('INSERT INTO followups(service,account,path,work_key,status,payload) VALUES (?,?,?,?,?,?)',
                (service,'baidu','/second',row['work_key'],'active',json.dumps(second))).lastrowid
            if update_first is True:
                self.followups.event(db,service,self.identifier,'update',row,{'episodes':[3],'files':[]})
            self.followups.event(db,service,identifier,'baseline',second,{'baseline_episodes':episodes})
            if update_first is False:
                self.followups.event(db,service,self.identifier,'update',row,{'episodes':[3],'files':[]})
        return service

    def test_late_second_drive_baseline_does_not_erase_same_batch_genuine_update(self):
        n=self.create(); self.configure(n); n.process()
        service=self.add_second_baseline([1,2,3],update_first=True)
        n.consume(service,self.resource['work_key'])
        n.dispatch(service,self.resource['work_key'])
        self.assertEqual(len(self.queue.list()),1)

    def test_genuine_update_after_second_baseline_in_same_batch_is_preserved(self):
        n=self.create(); self.configure(n); n.process()
        service=self.add_second_baseline([1,2,3],update_first=False)
        n.consume(service,self.resource['work_key'])
        n.dispatch(service,self.resource['work_key'])
        self.assertEqual(len(self.queue.list()),1)

    def test_late_baseline_never_discards_waiting_update(self):
        n=self.create(); self.configure(n); n.process()
        self.available=False; self.client.snapshot['files']=files(1,2,3); n.process()
        service=self.add_second_baseline([1,2,3])
        n.consume(service,self.resource['work_key'])
        self.available=True
        n.dispatch(service,self.resource['work_key'])
        self.assertEqual(len(self.queue.list()),1)


if __name__ == '__main__': unittest.main()
