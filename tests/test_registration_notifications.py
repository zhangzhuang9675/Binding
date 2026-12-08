"""Notification coverage from verified registration inventories; no remote writes."""
import copy
import json
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

from film_share.delivery_queue import DeliveryQueue
from film_share.followup import Followups
from film_share.resources import Resources
from film_share.update_notifications import UpdateNotifications
from film_share.web_store import WebStore


def issue(part, season=4):
    return [season, '期', 8, [part] if part else []]


class RegistrationNotificationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'web.sqlite3'
        with WebStore(self.path) as store:
            store.db.execute("INSERT INTO groups(channel,identifier,name,enabled) VALUES ('qq','123','测试群',1)")
            store.db.commit()
        self.resources = Resources(self.path)
        self.row = self.resources.save({'title':'节目','season':4,'description':'连载中','baidu_url':'https://pan.baidu.com/s/demo',
                                        'quark_url':'https://pan.quark.cn/s/demo'})
        self.credentials = lambda: ('http://fixture','fixture')
        self.legacy = Followups(self.path, self.credentials, self.resources)
        self.queue = DeliveryQueue(self.path)
        self.addCleanup(self.queue.close)
        self.observed = {self.row['id']: {drive: self.inventory(drive) for drive in ('baidu','quark')}}
        self.proofs = []
        self.failed = ''
        self.notices = self.new()

    def inventory(self, drive):
        target = {'drive':drive,'account':drive,'account_fingerprint':'sample','path':'/sample','folder_id':''}
        return {'target':target,'folder_id':'folder','instalments':[issue('上')], 'observed_at':'2026-01-01', 'checked_at':time.time()}

    def new(self):
        return UpdateNotifications(self.path,self.credentials,self.legacy,self.queue,self.verify,
                                   registration_inventories=lambda service, rows: copy.deepcopy(self.observed),
                                   registration_baseline=self.fresh_inventory)

    def fresh_inventory(self, service, rows):
        for entry in self.observed.values():
            for drive in entry.values():
                drive['checked_at'] = time.time()
        return copy.deepcopy(self.observed)

    def verify(self, key, items, sub):
        self.proofs.append(items)
        return {'drives':[{'drive':d, 'account':obs['target']['account'], 'path':obs['target']['path'],
                           'instalments':items, 'url':'https://test.invalid/'+d,
                           'state':'waiting_files' if self.failed == d else 'verified'} for d,obs in sub['registration_targets'].items()]}

    def configure(self, **options):
        return self.notices.configure({'work_key':self.row['work_key'],'enabled':True,'group_ids':[1],
                                       'baidu_url':'','quark_url':'',**options})

    def add(self, drive, item):
        self.observed[self.row['id']][drive]['instalments'].append(item)

    def test_opt_in_without_followup_lists_and_waits_for_same_part_across_drives(self):
        self.assertEqual(self.notices.tracked(self.notices.service()),[])
        self.assertEqual(self.notices.state()['works'][0]['work_key'],self.row['work_key'])
        self.configure()
        self.add('baidu',issue('下')); self.add('quark',issue('下',3)); self.add('quark',issue('中'))
        self.assertEqual(self.notices.process()['queued'],0)
        self.assertEqual(self.proofs,[])
        self.add('quark',issue('下')); self.failed = 'quark'
        self.assertEqual(self.notices.process()['queued'],0)
        self.failed = ''
        self.assertEqual(self.new().process()['queued'],1)
        self.assertEqual(self.new().process()['queued'],0)
        job = self.queue.list()[0]
        self.assertIn('第4季第8期下',job['text'])
        self.assertNotIn('第8期上',job['text'])
        self.assertEqual(self.notices.state()['batches'][0]['instalments'],[issue('下')])

    def test_one_drive_present_at_opt_in_then_other_catches_up(self):
        self.add('baidu', issue('下'))
        self.configure()
        self.assertEqual(self.notices.process()['queued'], 0)
        self.add('quark', issue('下'))
        self.assertEqual(self.notices.process()['queued'], 1)
        self.assertEqual(self.notices.state()['batches'][0]['instalments'], [issue('下')])
        self.assertEqual(self.new().process()['queued'], 0)

    def test_absent_drive_does_not_shrink_required_set_or_erase_late_baseline(self):
        later = self.observed[self.row['id']].pop('quark')
        self.configure()
        self.add('baidu',issue('下'))
        self.assertEqual(self.notices.process()['queued'],0)
        later['checked_at'] = time.time()
        later['instalments'].append(issue('下')); self.observed[self.row['id']]['quark'] = later
        self.assertEqual(self.notices.process()['queued'],1)

    def test_union_of_combined_file_and_individual_half_announces_only_new_parts(self):
        self.configure()
        self.add('baidu', [4,'期',8,['上','下']])
        self.add('quark', issue('下'))
        self.assertEqual(self.notices.process()['queued'],1)
        self.assertEqual(self.notices.state()['batches'][0]['instalments'],[issue('下')])

    def test_incomplete_ownership_and_proof_races_cannot_enqueue(self):
        self.configure()
        for d in ('baidu','quark'):
            self.add(d,issue('下'))
        verify = self.notices.verified_links
        def switched(*args):
            result = verify(*args)
            self.observed[self.row['id']]['quark']['target']['account_fingerprint'] = 'different-account'
            return result
        self.notices.verified_links = switched
        self.assertEqual(self.notices.process()['queued'],0)
        self.notices.verified_links = verify
        self.resources.delete(self.row['id'])
        self.assertEqual(self.notices.state()['works'],[])
        self.assertEqual(self.notices.process()['queued'],0)

    def test_delete_during_verification_or_before_job_claim(self):
        self.configure()
        for d in ('baidu','quark'):
            self.add(d,issue('下'))
        self.assertEqual(self.notices.process()['queued'],1)
        job = self.queue.list()[0]
        for d in ('baidu','quark'):
            self.add(d,issue('中'))
        def delete(*args):
            self.resources.delete(self.row['id'])
            return self.verify(*args)
        self.notices.verified_links = delete
        self.assertEqual(self.notices.process()['queued'],0)
        self.assertFalse(self.notices.allow_job(self.queue.db,job))
        self.assertEqual(self.queue.get(job['id'])['status'],'cancelled')
        self.assertEqual(len(self.notices.state()['batches']),1)

    def test_two_workers_create_one_group_job_and_repeat_save_preserves_it(self):
        self.configure()
        for d in ('baidu','quark'):
            self.add(d,issue('下'))
        second=self.new()
        def race(*args):
            second.process()
            return self.verify(*args)
        self.notices.verified_links=race
        self.assertEqual(self.notices.process()['queued'],0)
        self.configure()
        self.assertEqual(len(self.queue.list()),1)
        self.assertTrue(self.notices.allow_job(self.queue.db,self.queue.list()[0]))

    def test_single_enabled_drive_and_episode_number_are_enough(self):
        self.row = self.resources.save({'title':'另一作品', 'season':1, 'description':'连载中',
                                        'baidu_url':'https://pan.baidu.com/s/another'})
        target = self.inventory('baidu')
        target['instalments'] = [[1,'集',1,[]]]
        self.observed[self.row['id']] = {'baidu':target}
        self.configure()
        self.add('baidu', [1,'集',2,[]])
        self.assertEqual(self.notices.process()['queued'],1)
        batch = self.notices.state(self.row['work_key'])['batches'][0]
        self.assertEqual(batch['episodes'],[2])
        self.assertEqual(batch['instalments'],[[1,'集',2,[]]])
        self.assertIn('百度网盘',batch['text'])
        self.assertNotIn('夸克网盘',batch['text'])

    def test_stale_inventory_before_opt_in_does_not_broadcast_existing_files(self):
        self.notices.registration_baseline = None
        self.configure()
        for drive in ('baidu','quark'):
            self.add(drive, issue('下'))
            self.observed[self.row['id']][drive]['checked_at'] = time.time()
        self.assertEqual(self.notices.process()['queued'],0)
        for drive in ('baidu','quark'):
            self.add(drive, issue('中'))
        self.assertEqual(self.notices.process()['queued'],1)
        self.assertNotIn('第8期下',self.queue.list()[0]['text'])

    def test_adding_an_enabled_drive_cancels_old_claim_and_rechecks_pending_instalment(self):
        self.row = self.resources.save({'title':'单盘转双盘', 'season':4, 'description':'连载中',
                                        'baidu_url':'https://pan.baidu.com/s/one'})
        self.observed[self.row['id']] = {'baidu': self.inventory('baidu')}
        self.configure()
        self.add('baidu', issue('下'))
        self.assertEqual(self.notices.process()['queued'], 1)
        job, = self.queue.list()
        self.row = self.resources.save({'id':self.row['id'], 'title':'单盘转双盘','season':4,'description':'连载中',
                                        'baidu_url':'https://pan.baidu.com/s/one',
                                        'quark_url':'https://pan.quark.cn/s/two'})
        self.assertIsNone(self.queue.claim(job['id'], can_claim=self.notices.allow_job))
        self.assertEqual(self.queue.get(job['id'])['status'], 'cancelled')
        self.assertEqual(self.new().process()['queued'], 0)
        self.observed[self.row['id']]['quark'] = self.inventory('quark')
        self.assertEqual(self.new().process()['queued'], 0)
        self.add('quark', issue('下'))
        self.assertEqual(self.new().process()['queued'], 1)
        pending, = self.queue.list(['pending'])
        for value in ('百度网盘','夸克网盘','第4季第8期下'):
            self.assertIn(value, pending['text'])
        self.assertEqual(self.new().process()['queued'], 0)

    def test_edited_link_reissues_only_known_unsent_recipients_and_checks_new_link(self):
        with WebStore(self.path) as store, store.db:
            for i in (2,3,4):
                store.db.execute("INSERT INTO groups(channel,identifier,name,enabled) VALUES ('qq',?,?,1)",
                                 (str(100*i),f'测试群{i}'))
        self.configure(group_ids=[1,2,3,4])
        for drive in ('baidu','quark'):
            self.add(drive, issue('下'))
        self.assertEqual(self.notices.process()['queued'], 4)
        jobs = {job['group_id']:job for job in self.queue.list()}
        for g,result in ((1,'sent'),(2,'unknown'),(3,'failed')):
            job=jobs[g]
            self.queue.claim(job['id'],can_claim=self.notices.allow_job)
            self.queue.finish(job['id'],result)
        url='https://pan.baidu.com/s/corrected'
        self.configure(group_ids=[1,2,3,4], baidu_url=url)
        self.assertEqual(self.queue.get(jobs[4]['id'])['status'], 'cancelled')
        self.assertEqual(self.queue.get(jobs[3]['id'])['status'], 'cancelled')
        previous = self.notices.verified_links
        def verify(key, items, sub):
            self.assertEqual(sub['urls']['baidu'],url)
            proof=previous(key,items,sub)
            next(d for d in proof['drives'] if d['drive']=='baidu')['url']=url
            return proof
        self.notices.verified_links=verify
        self.assertEqual(self.notices.process()['queued'], 2)
        self.assertEqual(self.new().process()['queued'], 0)
        pending=self.queue.list(['pending'])
        self.assertEqual({j['group_id'] for j in pending},{3,4})
        self.assertTrue(all(url in j['text'] for j in pending))

    def test_adding_and_removing_groups_only_redirects_outstanding_updates(self):
        with WebStore(self.path) as store, store.db:
            for i in (2,3,4):
                store.db.execute("INSERT INTO groups(channel,identifier,name,enabled) VALUES ('qq',?,?,1)",
                                 (str(100*i),f'测试群{i}'))
        self.configure(group_ids=[1,2])
        for drive in ('baidu','quark'):
            self.add(drive, issue('下'))
        self.assertEqual(self.notices.process()['queued'],2)
        jobs = {j['group_id']:j for j in self.queue.list()}
        self.queue.claim(jobs[1]['id'],can_claim=self.notices.allow_job)
        self.queue.finish(jobs[1]['id'],'sent')
        self.configure(group_ids=[1,3])
        self.assertEqual(self.queue.get(jobs[2]['id'])['status'],'cancelled')
        self.assertEqual(self.new().process()['queued'],1)
        job,=self.queue.list(['pending'])
        self.assertEqual(job['group_id'],3)
        self.queue.claim(job['id'],can_claim=self.notices.allow_job)
        self.queue.finish(job['id'],'sent')
        self.configure(group_ids=[1,3,4])
        self.assertEqual(self.new().process()['queued'],0)

    def test_delete_one_registration_rechecks_unsent_groups_against_surviving_dual_drive(self):
        from film_share.registration_retirement import stop_delivery
        with WebStore(self.path) as store, store.db:
            for group in (2, 3, 4):
                store.db.execute("INSERT INTO groups(channel,identifier,name,enabled) VALUES ('qq',?,?,1)",
                                 (str(100 * group), f'测试群{group}'))
        peer = self.resources.save({'title':'节目', 'season':4, 'description':'连载中',
                                    'baidu_url':'https://pan.baidu.com/s/other',
                                    'quark_url':'https://pan.quark.cn/s/other'}, work_key=self.row['work_key'])
        self.observed[peer['id']] = copy.deepcopy(self.observed[self.row['id']])
        self.configure(group_ids=[1,2,3,4])
        for both in self.observed.values():
            for entry in both.values():
                entry['instalments'].append(issue('下'))
        self.assertEqual(self.notices.process()['queued'], 4)
        jobs = {j['group_id']:j for j in self.queue.list()}
        for group, result in [(1, 'sent'), (2, 'unknown'), (4, 'failed')]:
            job_id = jobs[group]['id']
            self.queue.claim(job_id, can_claim=self.notices.allow_job)
            self.queue.finish(job_id, result)
        with closing(self.notices.connect()) as db, db:
            # Group 3's obsolete proof was already cancelled for rechecking before deletion.
            db.execute("UPDATE update_batches SET registration_scope=''")
            self.assertFalse(self.notices.allow_job(db, jobs[3]))
            self.resources.delete(self.row['id'], db=db)
            stop_delivery(db, self.row)
        self.assertEqual(self.queue.get(jobs[3]['id'])['status'], 'cancelled')
        self.assertEqual(self.queue.get(jobs[4]['id'])['status'], 'cancelled')
        remaining = self.observed[peer['id']]['quark']['instalments']
        remaining.remove(issue('下'))
        self.assertEqual(self.new().process()['queued'], 0)
        remaining.append(issue('下'))
        self.assertEqual(self.new().process()['queued'], 2)
        self.assertEqual({j['group_id'] for j in self.queue.list(['pending'])}, {3, 4})
        self.assertEqual(self.new().process()['queued'], 0)
        self.assertEqual(self.queue.get(jobs[1]['id'])['status'], 'sent')
        self.assertEqual(self.queue.get(jobs[2]['id'])['status'], 'unknown')

    def test_unclaimed_batch_from_previous_release_is_reverified_after_restart(self):
        self.configure()
        for drive in ('baidu','quark'):
            self.add(drive, issue('下'))
        self.assertEqual(self.notices.process()['queued'],1)
        with closing(self.notices.connect()) as db,db:
            db.execute("UPDATE update_batches SET registration_scope=''")
        self.assertEqual(self.new().process()['queued'],1)
        self.assertEqual(self.new().process()['queued'],0)
        self.assertCountEqual([j['status'] for j in self.queue.list()],['cancelled','pending'])

    def test_explicit_full_issue_already_notified_does_not_repeat_as_later_parts(self):
        self.configure()
        full = [4,'期',9,[]]
        for drive in ('baidu','quark'):
            self.add(drive,full)
            self.observed[self.row['id']][drive]['full'] = [full]
        self.add('baidu',[4,'期',9,['上']])
        previous = self.notices.verified_links
        def verify(key,items,sub):
            self.assertTrue(all(o['required_full']==[full] for o in sub['registration_targets'].values()))
            return previous(key,items,sub)
        self.notices.verified_links=verify
        self.assertEqual(self.notices.process()['queued'],1)
        self.assertIn('第9期（完整版）',self.queue.list()[0]['text'])
        self.assertEqual(self.notices.state()['batches'][0]['instalments'],[full])
        for drive in ('baidu','quark'):
            self.add(drive,[4,'期',9,['下']])
        self.assertEqual(self.new().process()['queued'],0)

    def test_legacy_waiting_job_is_not_dispatched(self):
        self.configure()
        with closing(self.notices.connect()) as db,db:
            row = db.execute("SELECT * FROM groups").fetchone()
            batch = db.execute("""INSERT INTO update_batches(service,work_key,title,episodes,status,text)
                VALUES (?,?,?,'[8]','queued','旧通知')""",
                (self.notices.service(), self.row['work_key'], self.row['title'])).lastrowid
            job = self.queue.enqueue([dict(row)],{'title':'节目','text':'旧通知'},'legacy',
                                     subscription_version='1',db=db)[0]
            db.execute('INSERT INTO update_batch_jobs VALUES (?,?)',(batch,job['id']))
        self.new()
        self.assertEqual(self.queue.get(job['id'])['status'],'cancelled')
        self.assertEqual(self.notices.state()['batches'][0]['instalments'],[])


