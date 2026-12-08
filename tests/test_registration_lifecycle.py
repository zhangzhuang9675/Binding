import copy
import json
import unittest
from contextlib import closing

from film_share.registration_lifecycle import registration_lifecycle, source_completion_transition
from film_share.incremental_selection import owned_instalments
from film_share.registration_sync import _combine
from film_share.source_progress import extract_source_progress
from tests import test_registration_owned_sync as owned_tests


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.row = {'id': 1, 'title': '春山', 'season': 1, 'description': '已完结，共3集',
                    'baidu_url': 'https://pan.baidu.com/s/fake', 'quark_url': 'https://pan.quark.cn/s/fake'}

    def lifecycle(self, baidu, quark=None, source=None):
        both = {'baidu': {'instalments': baidu}}
        if quark is not None:
            both['quark'] = {'instalments': quark}
        return registration_lifecycle(self.row, source or {}, both)

    def test_all_numbers_and_all_registered_drives_required(self):
        full = [[1, '集', n, []] for n in range(1, 4)]
        self.assertFalse(self.lifecycle(full)['ready_to_delete'])
        gap = self.lifecycle(full, [full[0], full[2]])
        self.assertEqual(gap['status'], 'completed')
        self.assertIn('夸克缺第2集', gap['message'])
        self.assertTrue(self.lifecycle(full, full)['ready_to_delete'])
        del self.row['quark_url']
        self.assertTrue(self.lifecycle(full)['ready_to_delete'])

    def test_unit_and_season_cannot_cross_and_foreign_extra_index_blocks_reminder(self):
        complete = [[1, '集', n, []] for n in range(1, 4)]
        for other in ([[2, '集', n, []] for n in range(1, 4)],
                      [[1, '期', n, []] for n in range(1, 4)],
                      complete + [[1, '集', 4, []]]):
            self.assertFalse(self.lifecycle(complete, other)['ready_to_delete'])

    def test_variety_parts_and_missing_middle_are_checked_on_every_drive(self):
        self.row['description'] = '已完结，共三期'
        common = [[1, '期', 1, []], [1, '期', 2, ['上', '下']]]
        upper = common + [[1, '期', 3, ['上']]]
        full = common + [[1, '期', 3, ['上', '下']]]
        self.assertIn('百度缺第3期下', self.lifecycle(upper, full)['message'])
        filmed = {'segmented': {'3': '上中下'}}
        self.assertFalse(self.lifecycle(full, full, filmed)['ready_to_delete'])
        self.assertIn('第3期中', self.lifecycle(full, full, filmed)['message'])
        self.assertTrue(self.lifecycle(full, full)['ready_to_delete'])
        self.row['description'] = '共三期'
        self.assertFalse(self.lifecycle(full, full, {'total_unit':'期','total_episodes':3,'last_file':[3,'期']})['ready_to_delete'])
        self.row['corrections'] = {'series_status': 'completed'}
        self.assertTrue(self.lifecycle(full, full, {'total_unit':'期','total_episodes':3,'last_file':[3,'期']})['ready_to_delete'])

    def test_admin_corrections_win_over_remote_state_and_forecast_not_proof(self):
        self.row['description'] = '预计下周完结，共3集'
        self.assertEqual(self.lifecycle([], [])['status'], 'unknown')
        self.assertEqual(self.lifecycle([], [], {'last_file':[3,'集']})['status'], 'completed')
        self.row['corrections'] = {'series_status': 'ongoing'}
        self.assertEqual(self.lifecycle([], [], {'series_status':'completed','last_file':[3,'集']})['status'], 'ongoing')

    def test_scoped_live_source_status_number_and_parts(self):
        self.row['description'] = '剧集'
        snap = {'state':'available','complete':True,'title':'春山 共3期',
                'description':'已完结','files':[{'path':'2026.11.21-第3期上.mp4','name':'2026.11.21-第3期上.mp4','size':123},
                                               {'path':'春山/第3期/中.mp4','name':'中.mp4','size':123}]}
        claim = extract_source_progress(self.row, snap, trusted_registration_source=True)
        self.assertEqual((claim['series_status'], claim['segmented'], claim['last_file']), ('completed', {'3':'上中'}, 3))
        stored, _ = _combine({}, [claim], self.row, all_read=True)
        self.assertEqual(stored['segmented'], {'3':'上中'})
        self.assertEqual(stored['last_file'], [3, '期'])
        contrary = {**claim, 'series_status':'ongoing', 'total_episodes':4}
        stored, _ = _combine(stored, [claim, contrary], self.row, all_read=True)
        self.assertEqual(stored['series_status'], 'unknown')
        self.assertTrue(stored['conflicting_totals'])
        self.assertNotIn('series_status', extract_source_progress(
            self.row, {**snap, 'title':'其他作品','description':'已完结','files':[]}, trusted_registration_source=True))

    def test_variant_part_markers_dates_and_ambiguous_numbered_parts(self):
        self.row['description'] = '已完结，共1期'
        path = '/春山'
        def inventory(*names):
            files = [{'name': name, 'path': path + '/' + name, 'size': 321} for name in names]
            return owned_instalments(self.row, {'complete': True, 'files': files}, path)
        upper = inventory('第1期上半集4K.mp4')
        lower = inventory('第1期 2026.11.29（下）.mkv')
        both = inventory('第1期（上集）+（下集）.mp4')
        self.assertEqual(upper, [[1,'期',1,['上']]])
        self.assertEqual(lower, [[1,'期',1,['下']]])
        self.assertEqual(both, [[1,'期',1,['上','下']]])
        self.assertFalse(self.lifecycle(upper, both)['ready_to_delete'])
        self.assertFalse(self.lifecycle(upper, lower)['ready_to_delete'])
        self.assertTrue(self.lifecycle(both, both)['ready_to_delete'])
        self.assertIsNone(inventory('第1期.Part.2.mp4'))
        self.assertIsNone(inventory('2026.11.29 上.mkv'))

    def test_complete_edition_and_parts_prove_same_issue_without_guessing_unmarked_files(self):
        from film_share.incremental_selection import select_missing_files
        from film_share.registration_owned_sync import _observation
        from unittest.mock import Mock
        self.row['description'] = '已完结，共1期'
        path = '/春山'
        def files(names, root):
            return [{'name': n, 'path': root + n, 'fid': str(i+1), 'size': 200} for i, n in enumerate(names)]
        def owned(drive, names):
            snap = {'state':'available','complete':True,'folder_id':'folder', 'account_name':drive, 'drive_type':drive,
                    'files':files(names, path+'/')}
            client = Mock()
            client.registration_snapshot.return_value = snap
            target = {'account':drive,'drive':drive,'path':path,'folder_id':'folder'}
            return _observation(self.row, client, target)['_inventory'], snap
        names = ['第1期上.mp4','第1期下.mp4']
        separate, _ = owned('quark', names)
        _, empty = owned('baidu', [])
        versions = {'state':'available','complete':True,'files':files(['第1期上.mp4','第1期完整版.mkv'],'')}
        self.assertEqual([f['name'] for f in select_missing_files(self.row,versions,empty,path)], ['第1期完整版.mkv'])
        for name, matched in [('第1期完整版.mkv', True),('第1期.mkv',False),('第1期非完整版.mkv',False)]:
            with self.subTest(name=name):
                first, snap = owned('baidu', [name])
                inventory = {'baidu':first, 'quark': separate}
                self.assertEqual(registration_lifecycle(self.row,{},inventory)['ready_to_delete'],matched)
                source = {'state':'available','complete':True,'files':files(names,'')}
                self.assertEqual(select_missing_files(self.row,source,snap,path), [])
                if not matched:
                    self.assertIn('未标分段', registration_lifecycle(self.row,{},inventory)['message'])

    def test_conflicting_source_seasons_prevent_stale_full_inventory_prompt(self):
        full = [[1,'集',i,[]] for i in range(1,4)]
        first = {'season':1, 'unit':'集', 'latest_episode':3, 'last_file':3}
        prior = {'latest':[3,'集'], 'total':[3,'集'], 'series_status':'completed', 'season':1}
        result, _ = _combine(prior, [first,{**first,'season':2}], self.row, all_read=True)
        self.assertTrue(result['conflicting_seasons'])
        self.assertFalse(self.lifecycle(full, full, result)['ready_to_delete'])
        settled, _ = _combine(result, [first], self.row, all_read=True)
        self.assertNotIn('conflicting_seasons', settled)

    def test_finale_arriving_after_manual_ongoing_and_repeated_evidence(self):
        self.row['corrections'] = {'series_status':'ongoing'}
        first = {'last_file':[2,'集'], 'latest':[2,'集'], 'total':[3,'集'], 'series_status':'ongoing'}
        source_completion_transition(self.row, {}, first, [{'last_file':2,'unit':'集','series_status':'ongoing'}], 1, True)
        self.assertNotIn('completion_transition', first)
        finale = {**first, 'latest':[3,'集'], 'last_file':[3,'集']}
        claim = {'last_file':3,'unit':'集'}
        partial = dict(finale)
        source_completion_transition(self.row, first, partial, [claim], 2, False)
        self.assertNotIn('completion_transition', partial)
        source_completion_transition(self.row, partial, finale, [claim], 3, True)
        self.assertEqual(finale['completion_transition'], 3)
        self.assertNotIn('series_status', finale)
        source = {'last_file':[3,'集'],'total_episodes':3,'total_unit':'集','new_completion':True}
        self.assertEqual(self.lifecycle([], [], source)['status'], 'completed')
        self.assertEqual(self.lifecycle([], [], {**source,'new_completion':False})['status'], 'ongoing')
        stale = {**finale, 'last_file':[2,'集'],'latest':[2,'集']}
        source_completion_transition(self.row, finale, stale, [{'last_file':2,'unit':'集'}], 4, True)
        repeated = dict(finale)
        source_completion_transition(self.row, stale, repeated, [claim], 5, True)
        self.assertEqual(repeated['completion_transition'], 3)

    def test_only_a_new_explicit_variety_finale_can_supersede_manual_ongoing(self):
        self.row['corrections'] = {'series_status':'ongoing', 'total_episodes':3}
        earlier = {'latest':[2,'期'], 'last_file':[2,'期'], 'total':[3,'期']}
        current = {**earlier,'latest':[3,'期'],'last_file':[3,'期']}
        source_completion_transition(self.row, earlier, current, [{'unit':'期','last_file':3}], 1, True)
        self.assertNotIn('completion_transition', current)
        confirmed = {**current,'series_status':'completed'}
        claim = {'unit':'期','last_file':3,'series_status':'completed'}
        source_completion_transition(self.row, current, confirmed, [claim], 2, True)
        self.assertEqual(confirmed['completion_transition'], 2)
        same = dict(confirmed)
        source_completion_transition(self.row, confirmed, same, [claim], 3, True)
        self.assertEqual(same['completion_transition'], 2)
        initial = {**current, 'series_status':'completed'}
        initial.pop('release_reference', None)
        source_completion_transition(self.row, {}, initial, [claim], 5, True)
        self.assertNotIn('completion_transition', initial)


class VerifiedInventoryTests(unittest.TestCase):
    setUp = owned_tests.RegistrationOwnedSyncTests.setUp
    snapshot = staticmethod(owned_tests.RegistrationOwnedSyncTests.snapshot)

    def test_inventory_is_private_revalidated_and_separate_from_last_known_counts(self):
        self.sync.cycle()
        service = self.app.service_id()
        def reads():
            return self.sync.inventories(service, [self.row], self.config).get(self.row['id'], {})
        both = reads()
        self.assertEqual(both['baidu']['instalments'], [[1,'集',1,[]],[1,'集',3,[]]])
        projected, lifecycle = self.sync.project_all(service, [self.row], self.client.read_data, {})
        self.assertNotIn('_inventory', projected[self.row['id']]['baidu'])
        self.assertFalse(lifecycle[self.row['id']]['ready_to_delete'])
        initial = copy.deepcopy(projected[self.row['id']]['baidu'])
        self.client.registration_snapshot.side_effect = lambda account,path: (
            {**self.snapshot(account,path,[]), 'complete':False} if account=='B' else self.snapshot(account,path,[1,2,3]))
        self.sync.cycle(resource_ids={self.row['id']}, force=True)
        self.assertEqual(set(reads()), {'quark'})
        self.assertEqual(self.sync.project(service,[self.row],self.client.read_data)[self.row['id']]['baidu'],initial)
        self.config['accounts'][1]['cookie'] = 'changed'
        self.assertFalse(reads())

    def test_stale_cached_proof_is_not_a_removal_or_notification_signal(self):
        self.sync.cycle()
        with closing(self.app.resources.connect()) as db, db:
            db.execute('UPDATE registration_owned_sync SET next_check=0')
        self.assertFalse(self.sync.inventories(self.app.service_id(), [self.row], self.config))

    def test_nonmedia_only_folder_reports_zero_after_complete_scan(self):
        self.sync.cycle()
        service = self.app.service_id()
        public = self.sync.project(service,[self.row], self.client.read_data)[self.row['id']]
        def extra(account, path):
            return {**self.snapshot(account, path, []), 'files':[{'name':'说明.txt','path':path+'/说明.txt','size':22}]}
        self.client.registration_snapshot.side_effect = extra
        self.sync.cycle(force=True)
        self.assertEqual(public['baidu']['count'], 2)
        self.assertEqual(self.sync.project(service,[self.row],self.client.read_data)[self.row['id']]['baidu']['count'], 0)
        self.assertEqual(self.sync.inventories(service,[self.row],self.config)[self.row['id']]['baidu']['instalments'], [])
        with closing(self.app.resources.connect()) as db, db:
            db.execute('DELETE FROM registration_owned_sync')
        self.sync.cycle(force=True)
        self.assertEqual(self.sync.project(service,[self.row],self.client.read_data)[self.row['id']]['baidu']['count'], 0)
        self.assertEqual(self.sync.inventories(service,[self.row],self.config)[self.row['id']]['baidu']['instalments'], [])

    def test_editing_ongoing_after_the_finale_wins_over_the_old_scan(self):
        from datetime import datetime
        import time
        from film_share.registration_sync import _scope
        service = self.app.service_id()
        self.row = self.app.resources.save({**self.form, 'id':self.row['id'], 'corrections':{'series_status':'ongoing'}})
        t = datetime.fromisoformat(self.row['series_status_updated_at']).timestamp() + .001
        while time.time() < t + .005:
            time.sleep(.005)
        values = {'latest':[30,'集'],'total':[30,'集'],'last_file':[30,'集'],'completion_transition':t}
        with closing(self.app.resources.connect()) as db, db:
            db.execute('INSERT INTO registration_source_sync(service,resource_id,scope,resource_version,checked_at,next_check,observed_at,progress) VALUES(?,?,?,?,?,?,?,?)',
                       (service,self.row['id'],_scope(self.row),self.row['updated_at'],t,t+300,self.row['updated_at'],json.dumps(values)))
        def status(row):
            evidence = self.app.registration_sync.project(service, [row])[row['id']]
            return registration_lifecycle(row,evidence,{})['status']
        self.assertEqual(status(self.row),'completed')
        # An unrelated edit or implicit upsert must preserve the earlier manual status date.
        form = {**self.form, 'corrections':{'series_status':'ongoing'}, 'description':'新说明'}
        self.assertEqual(status(self.app.resources.save({**form, 'id':self.row['id']})), 'completed')
        self.assertEqual(status(self.app.resources.save(form)), 'completed')
        self.app.resources.save({**form, 'id': self.row['id'], 'corrections': {'series_status': 'completed'}})
        self.assertEqual(status(self.app.resources.save({**form, 'id': self.row['id']})), 'ongoing')
