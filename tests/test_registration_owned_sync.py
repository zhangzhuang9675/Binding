import json
import tempfile
import unittest
from contextlib import closing
from unittest.mock import Mock

from film_share.cas_client import CasError
from film_share.incremental_journal import incremental_run, transfer_target
from film_share.registration_destinations import resolve_registration_destinations
from film_share.web_services import WebApp
from film_share.web_store import WebStore


class RegistrationOwnedSyncTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.app = WebApp(temp.name)
        self.addCleanup(self.app.deliveries.close)
        with WebStore(self.app.web_path) as store:
            store.update({'cas_base_url': 'http://fixture.invalid', 'cas_token': 'test'})
        self.client = Mock(spec=['read_data', 'registration_snapshot'])
        self.config = {'accounts': [{'name': 'B', 'drive_type': 'baidu'}, {'name': 'Q', 'drive_type': 'quark'}],
                       'tasklist': []}
        self.client.read_data.return_value = self.config
        self.app._read_transfer_data = self.client.read_data
        self.app.transfer_links.task_reader = self.client.read_data
        self.sync = self.app.owned_sync
        self.sync.client_factory = lambda *_: self.client
        self.form = {'title': '示例剧', 'season': 1, 'description': '共30集',
                     'quark_url': 'https://pan.quark.cn/s/fixture', 'baidu_url': 'https://pan.baidu.com/s/fixture'}
        self.row = self.app.resources.save(self.form)
        for drive, name in [('baidu', 'B'), ('quark', 'Q')]:
            task = {'account_name': name, 'taskname': '示例剧', 'savepath': '/示例剧', 'shareurl': self.form[drive + '_url']}
            self.config['tasklist'].append(task)
            self.app.transfer_links.confirm(self.row['id'], self.row['work_key'], task, self.app.transfer_links.task_key(task))
        self.client.registration_snapshot.side_effect = lambda account, path: self.snapshot(account, path, [1, 3])

    @staticmethod
    def snapshot(account, path, numbers):
        names = [f'示例剧.S01E{n:02}.mkv' for n in numbers]
        return {'complete': True, 'account_name': account, 'drive_type': 'baidu' if account == 'B' else 'quark',
                'folder_id': path if account == 'B' else 'fid-quark',
                'files': [{'name': name, 'path': path + '/' + name, 'size': 9000} for name in names]}

    def owned(self):
        return self.app.resource_list()['items'][0]['owned_progress']

    def test_notification_identifies_unbound_drive_and_unrecognized_files_without_reusing_old_proof(self):
        notices = self.app.update_notifications
        with WebStore(self.app.web_path) as store:
            store.db.execute("INSERT INTO groups(channel,identifier,name,enabled) VALUES ('qq','123','示例群',1)")
            store.db.commit()
        notices.configure({'work_key': self.row['work_key'], 'enabled': True, 'group_ids': [1],
                           'baidu_url': '', 'quark_url': ''})
        initial = self.owned()
        original = self.client.registration_snapshot.side_effect
        task = self.config['tasklist'].pop(0)
        def ambiguous(account, path):
            snapshot = original(account, path)
            snapshot['files'].append({'name': '无法识别.mp4', 'path': path + '/无法识别.mp4', 'size': 500})
            return snapshot
        self.client.registration_snapshot.side_effect = ambiguous
        self.sync.cycle(force=True)
        self.assertEqual(notices.process()['queued'], 0)
        blocked = notices.state()['subscriptions'][0]
        self.assertEqual(blocked['status'], 'needs_review')
        self.assertIn('百度网盘未匹配', blocked['message'])
        self.assertIn('夸克网盘无法确认集期', blocked['message'])
        self.assertNotIn('无法识别.mp4', blocked['message'])
        self.assertEqual(self.owned()['quark'], initial['quark'])
        self.assertFalse(self.app._registration_inventories(self.app.service_id(), [self.row]))
        self.config['tasklist'].insert(0, task)
        self.client.registration_snapshot.side_effect = CasError('offline')
        self.sync.cycle(force=True)
        self.assertEqual(notices.process()['queued'], 0)
        self.assertEqual(notices.state()['subscriptions'][0]['status'], 'waiting_baseline')
        self.client.registration_snapshot.side_effect = original
        self.sync.cycle(force=True)
        self.assertEqual(notices.process()['queued'], 0)
        self.assertEqual(notices.state()['subscriptions'][0]['status'], 'waiting_update')

    def test_manual_refresh_bypasses_interval_and_only_marks_new_observations_verified(self):
        self.sync.cycle()
        self.client.registration_snapshot.reset_mock()
        self.client.registration_snapshot.side_effect = lambda account, path: (
            self.snapshot(account, path, [1, 2, 3, 4]) if account == 'B'
            else {**self.snapshot(account, path, []), 'complete': False})
        result = self.app.refresh_registration_owned({'search': self.row['title'], 'page': 1})['items'][0]
        self.assertEqual(self.client.registration_snapshot.call_count, 2)
        self.assertEqual(result['owned_progress']['baidu']['count'], 4)
        self.assertEqual(result['owned_verification']['baidu']['status'], 'verified')
        self.assertEqual(result['owned_progress']['quark']['count'], 2)
        self.assertEqual(result['owned_verification']['quark']['status'], 'unavailable')
        self.sync.cycle = Mock()
        scoped = self.app.refresh_registration_owned({'work_key': self.row['work_key']})['resources'][0]
        self.assertNotEqual(scoped['owned_verification']['baidu']['status'], 'verified')
        self.sync.cycle.assert_called_once_with(resource_ids={self.row['id']}, force=True)

    def due(self):
        with closing(self.app.resources.connect()) as db, db:
            db.execute('UPDATE registration_owned_sync SET next_check=0')

    def reserve(self, *identities, drive='baidu'):
        service = self.app.service_id()
        target = resolve_registration_destinations(self.app,service,self.row,self.config)[drive]
        scope = {**target, 'service': service, 'resource': self.row}
        with incremental_run(scope, db_path=self.app.web_path) as journal:
            journal.reconcile([])
            journal.reserve([{'instalment': [1, unit, number, parts]} for unit, number, parts in identities])
        return transfer_target(scope)

    def attempts(self, target):
        with closing(self.app.resources.connect()) as db:
            return {r['number']:(r['attempt_id'],r['confirmed']) for r in db.execute(
                'SELECT number,attempt_id,confirmed FROM registration_file_transfers WHERE target=?', (target,))}

    def test_registration_shows_exact_per_drive_files_used_by_incremental_selection(self):
        from film_share.incremental_selection import select_missing_files
        source = {'complete': True, 'title': self.row['title'], 'files': [
            {'name': f'第{n}集.mp4', 'path': f'第{n}集.mp4', 'size': 9000, 'fid': str(n)} for n in range(1, 5)]}
        def listing(account, path):
            snapshot = self.snapshot(account, path, [1, 3] if account == 'B' else [2, 4])
            snapshot['files'].append({'name': 'highlights.mp4', 'path': path + '/highlights.mp4', 'size': 200})
            return snapshot
        self.client.registration_snapshot.side_effect = listing
        self.sync.cycle()
        row = self.app.resource_list()['items'][0]
        for account, drive, seen, missing in [('B', 'baidu', [1, 3], [2, 4]), ('Q', 'quark', [2, 4], [1, 3])]:
            check = row['owned_verification'][drive]
            self.assertEqual(check['status'], 'verified')
            self.assertEqual([item[2] for item in check['instalments']], seen)
            self.assertEqual(row['owned_progress'][drive]['count'], 2)
            files = select_missing_files(self.row, source, listing(account, '/示例剧'), '/示例剧')
            self.assertEqual([item['instalment'][2] for item in files], missing)

    def test_unidentified_release_does_not_erase_verified_files_or_prove_a_zero(self):
        def listing(account, path):
            snap = self.snapshot(account, path, [1, 3] if account == 'B' else [])
            name = 'Unknown.Title.S01E04.mkv'
            snap['files'].append({'name': name, 'path': path + '/' + name, 'size': 900})
            return snap
        self.client.registration_snapshot.side_effect = listing
        self.sync.cycle()
        row = self.app.resource_list()['items'][0]
        self.assertEqual(row['owned_verification']['baidu']['status'], 'partial')
        self.assertEqual(row['owned_progress']['baidu']['count'], 2)
        self.assertEqual(row['owned_verification']['quark']['status'], 'unavailable')
        self.assertNotIn('quark', row['owned_progress'])

    def test_run_without_new_files_queues_a_fresh_check_for_only_its_drive(self):
        self.sync.cycle()
        service = self.app.service_id()
        target = resolve_registration_destinations(self.app, service, self.row, self.config)['baidu']
        with incremental_run({**target, 'service': service, 'resource': self.row}, db_path=self.app.web_path) as journal:
            journal.reconcile([])
        checks = self.app.resource_list()['items'][0]['owned_verification']
        self.assertEqual(checks['baidu']['status'], 'pending')
        self.assertEqual(checks['quark']['status'], 'verified')
        self.client.registration_snapshot.reset_mock()
        self.sync.cycle()
        self.client.registration_snapshot.assert_called_once_with('B', '/示例剧')

    def test_absent_directory_requires_provider_proof_and_failure_invalidates_current_count(self):
        def listing(account, path):
            return {**self.snapshot(account, path, []), 'folder_id': None, 'confirmed_absent': account == 'Q'}
        self.client.registration_snapshot.side_effect = listing
        self.sync.cycle()
        row = self.app.resource_list()['items'][0]
        self.assertEqual(row['owned_verification']['baidu']['status'], 'unavailable')
        self.assertEqual(row['owned_verification']['quark']['status'], 'verified')
        self.assertEqual(row['owned_progress']['quark']['count'], 0)
        self.client.registration_snapshot.side_effect = CasError('offline')
        self.sync.cycle(force=True)
        row = self.app.resource_list()['items'][0]
        self.assertEqual(row['owned_verification']['quark']['status'], 'unavailable')
        self.assertEqual(row['owned_progress']['quark']['count'], 0)

    def test_directory_cycle_confirms_only_previously_reserved_and_seen_on_this_drive(self):
        baidu = self.reserve(('集',1,[]),('集',2,[]),('集',3,[]))
        quark = self.reserve(('集',1,[]), drive='quark')
        self.client.registration_snapshot.side_effect = lambda account,path: (
            self.snapshot(account,path,[1,3]) if account == 'B' else {**self.snapshot(account,path,[1]), 'complete':False})
        self.sync.cycle()
        self.assertEqual({n:c for n,(_,c) in self.attempts(baidu).items()}, {1:1,2:0,3:1})
        self.assertEqual(self.attempts(quark)[1][1],0)
        self.assertEqual(self.client.registration_snapshot.call_count,2)

    def test_new_attempt_created_during_listing_is_not_confirmed_by_old_scan(self):
        target = self.reserve(('集',1,[]))
        first = self.attempts(target)[1][0]
        def listing(account,path):
            if account == 'B':
                with closing(self.app.resources.connect()) as db, db:
                    db.execute("DELETE FROM registration_file_transfers WHERE target=? AND attempt_id=?",(target,first))
                    db.execute("""INSERT INTO registration_file_transfers(target,season,unit,number,parts)
                                  VALUES (?,1,'集',1,0)""",(target,))
            return self.snapshot(account,path,[1])
        self.client.registration_snapshot.side_effect = listing
        self.sync.cycle()
        replacement, confirmed = self.attempts(target)[1]
        self.assertNotEqual(replacement,first)
        self.assertEqual(confirmed,0)
        self.client.registration_snapshot.side_effect = lambda account,path:self.snapshot(account,path,[1])
        self.sync.cycle(force=True)
        self.assertEqual(self.attempts(target)[1],(replacement,1))

    def test_background_confirmation_rolls_back_if_inventory_cannot_be_saved(self):
        import sqlite3
        target = self.reserve(('集',1,[]))
        with closing(self.app.resources.connect()) as db, db:
            db.execute("""CREATE TRIGGER abort_inventory BEFORE INSERT ON registration_owned_sync
                          BEGIN SELECT RAISE(ABORT,'simulated persistence failure'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.sync.cycle()
        self.assertEqual(self.attempts(target)[1][1],0)

    def test_background_part_requires_named_part_or_explicit_complete_edition(self):
        target = self.reserve(('期',8,['下']))
        name = '示例剧第8期.mkv'
        def listing(account,path):
            return {**self.snapshot(account,path,[]),
                    'files':[{'name':name,'path':path+'/'+name,'size':100}]}
        self.client.registration_snapshot.side_effect = listing
        self.sync.cycle()
        self.assertEqual(self.attempts(target)[8][1],0)
        name = '示例剧第8期完整版.mkv'
        self.sync.cycle(force=True)
        self.assertEqual(self.attempts(target)[8][1],1)

    def test_public_list_and_detail_use_last_good_per_drive_even_when_offline(self):
        self.sync.cycle()
        initial = self.owned()
        self.assertEqual(set(initial), {'baidu', 'quark'})
        self.assertEqual((initial['baidu']['kind'], initial['baidu']['count'], initial['baidu']['latest']),
                         ('episode', 2, 3))
        self.assertTrue(initial['baidu']['observed_at'])
        scoped = self.app.work_associations(self.row['work_key'])['resources'][0]
        self.assertEqual(scoped['owned_progress'], initial)
        self.assertNotIn('fingerprint', json.dumps(initial))
        self.sync.cycle()
        self.assertEqual(self.client.registration_snapshot.call_count, 2)
        self.due()
        self.client.registration_snapshot.side_effect = lambda account, path: (
            self.snapshot(account, path, [1, 2, 3, 4]) if account == 'Q'
            else {**self.snapshot(account, path, []), 'complete': False})
        self.sync.cycle()
        refreshed = self.owned()
        self.assertEqual(refreshed['quark']['count'], 4)
        self.assertEqual(refreshed['baidu'], initial['baidu'])
        self.due()
        self.client.read_data.side_effect = CasError('offline')
        self.sync.cycle()
        self.assertEqual(self.owned(), refreshed)

    def test_malformed_config_preserves_counts_while_a_confirmed_account_removal_detaches_its_progress(self):
        self.sync.cycle()
        initial = self.owned()
        self.client.read_data.return_value = {'accounts': None}
        self.assertEqual(self.owned(), initial)
        self.due()
        self.sync.cycle()
        self.assertEqual(self.owned(), initial)
        self.client.read_data.return_value = self.config
        self.config['accounts'].pop(0)
        self.assertEqual(set(self.owned()), {'quark'})
        self.due()
        self.sync.cycle()
        self.client.read_data.side_effect = CasError('offline')
        self.assertEqual(set(self.owned()), {'quark'})

    def test_verified_empty_is_zero_but_wrong_account_cannot_replace_observation(self):
        self.sync.cycle()
        initial = self.owned()
        self.due()
        self.client.registration_snapshot.side_effect = lambda account, path: self.snapshot('Q', path, [])
        self.sync.cycle()
        self.assertEqual(self.owned()['baidu'], initial['baidu'])
        self.assertEqual((self.owned()['quark']['kind'], self.owned()['quark']['count']), ('empty', 0))

    def test_inflight_account_switch_does_not_publish_and_leaves_other_drive_usable(self):
        def switched(account, path):
            if account == 'B':
                self.config['accounts'][0]['cookie'] = 'other-user'
            return self.snapshot(account, path, [1])
        self.client.registration_snapshot.side_effect = switched
        self.sync.cycle()
        self.assertEqual(set(self.owned()), {'quark'})

    def test_output_from_old_directory_is_hidden_after_registration_edit(self):
        self.sync.cycle()
        self.assertEqual(len(self.owned()), 2)
        self.app.resources.save({**self.form, 'id': self.row['id'], 'baidu_save_path': '/新目录'})
        self.assertEqual(set(self.owned()), {'quark'})
        self.sync.cycle()
        self.assertEqual(set(self.owned()), {'quark'})
