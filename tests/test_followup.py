import copy
import json
import sqlite3
import re
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from film_share.cas_client import CasError, UnknownOutcome
from film_share.episodes import episode_number, missing_pattern, pattern_start_episode
from film_share.followup import Followups, task_key
from film_share.resources import Resources


def files(*numbers):
    return [{'fid': str(n), 'name': f'S01E{n:02}.mkv', 'path': f'S01E{n:02}.mkv', 'size': 100} for n in numbers]


class FakeClient:
    def __init__(self):
        self.task = {'taskname': '示例', 'account_name': 'q', 'savepath': '/影视/原名',
                     'shareurl': 'https://pan.quark.cn/s/old', 'pattern': '.*', 'replace': '',
                     'update_subdir': '.*', 'update_subdir_resave_mode': False}
        self.tasks = [copy.deepcopy(self.task)]
        self.snapshot = {'complete': True, 'files': files(1, 2), 'account_name': 'q', 'drive_type': 'quark'}
        self.sources = {self.task['shareurl']: {'state': 'invalid', 'complete': True, 'files': []}}
        self.writes = []
        self.unknown = False

    def followup_capabilities(self):
        return True

    def read_data(self):
        return {'accounts': [{'name': 'q', 'drive_type': 'quark', 'enabled': True}], 'tasklist': copy.deepcopy(self.tasks)}

    def followup_snapshot(self, account, path):
        snapshot = copy.deepcopy(self.snapshot)
        for entry in snapshot['files']:
            if not entry['path'].startswith('/'):
                entry['path'] = path + '/' + entry['path']
        return snapshot

    def followup_source(self, account, url):
        return copy.deepcopy(self.sources.get(url, {'state': 'unavailable', 'complete': False, 'files': []}))

    def followup_mutate(self, expected, action, replacement=None):
        self.writes.append((action, copy.deepcopy(expected), replacement))
        if expected not in self.tasks:
            raise CasError('conflict', 409)
        index = self.tasks.index(expected)
        if action == 'remove':
            self.tasks.pop(index)
        else:
            self.tasks[index] = {**expected, **replacement}
            self.tasks[index].pop('shareurl_ban', None)
        if self.unknown:
            raise UnknownOutcome('unknown')
        return {'success': True}


class EpisodeTests(unittest.TestCase):
    def test_start_episode_respects_separate_season_labels_and_ignores_episode_packs(self):
        pattern = re.compile(missing_pattern(set(), season=2, start_episode=12))
        for name in ['Season 02 EP20.mkv', '第002季 第20集.mkv', '剧.S2.E20.mp4', 'EP20-1080p.mp4']:
            with self.subTest(name=name):
                self.assertIsNotNone(pattern.search(name))
                self.assertEqual(episode_number(name, 2), 20)
        for name in ['Season 1 EP20.mkv', '第20季 第20集.mkv', '剧.S02.E20.Season 3.mp4',
                     'E12-E15.mkv', 'EP12+EP15.mkv', 'EP12-15.mkv', 'EP12EP15.mkv',
                     'EP12+15.mkv', '第12集、15集.mkv']:
            with self.subTest(name=name):
                self.assertIsNone(pattern.search(name))
                self.assertIsNone(episode_number(name, 2))

    def test_conservative_recognition_and_missing_filter(self):
        self.assertEqual(episode_number('剧.S01E013.1080p.mkv', 1), 13)
        self.assertEqual(episode_number('第03集.mp4', 1), 3)
        self.assertEqual(episode_number('EP04.mp4', 1), 4)
        self.assertEqual(episode_number('005.mkv', 1), 5)
        for name in ['S02E01.mkv', 'Show.S02.E01.mkv', 'Show.Season 2.E01.mkv', '剧第2季第1集.mkv', 'S01E01.预告.mp4', '2026.1080p.mkv', 'S01E01-E02.mkv', 'E01E02.mkv', '花絮03.mp4']:
            self.assertIsNone(episode_number(name, 1), name)
        pattern = re.compile(missing_pattern({1, 2}, 1))
        for name in ['S01E03.mkv', '剧.S01E13.1080p.mkv', 'E04.mp4', '第5集.mp4', '006.mkv']:
            self.assertTrue(pattern.search(name), name)
        for name in ['S01E01.mkv', 'E02.mp4', 'S02E03.mkv', 'S01E03.预告.mp4', '2026.1080p.mkv', 'S01E03-E04.mkv']:
            self.assertFalse(pattern.search(name), name)


class FollowupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'web.sqlite3'
        self.resources = Resources(self.path)
        self.resource = self.resources.save({'title': '示例剧', 'year': 2026, 'season': 1,
            'description': '1080p 连载中 共3集 更新至2集', 'quark_url': 'https://pan.quark.cn/s/old',
            'quark_folder': '原名'})
        self.client = FakeClient()
        self.credentials = lambda: ('http://fixture', 'fixture')
        self.core = Followups(self.path, self.credentials, self.resources, client_factory=lambda *_: self.client)

    def register(self, **changes):
        return self.core.register({'resource_id': self.resource['id'], 'task_index': 0,
                                  'task_key': task_key(self.client.tasks[0]),
                                  'series_completed': False, 'total_episodes': 3, **changes})

    def test_work_history_is_filtered_before_the_global_event_limit(self):
        selected = self.register()
        key = self.resource['work_key']
        with closing(self.core.connect()) as db, db:
            payload = json.loads(db.execute('SELECT payload FROM followups WHERE id=?', (selected['id'],)).fetchone()[0])
            other = db.execute('INSERT INTO followups(service,account,path,work_key,status,payload) VALUES (?,?,?,?,?,?)',
                (self.core.service(), 'q', '/other', 'work:' + 'f' * 24, 'active', json.dumps({
                    **payload, 'path': '/other', 'work_key': 'work:' + 'f' * 24}))).lastrowid
            db.executemany('INSERT INTO followup_events(service,followup_id,kind,title,detail) VALUES (?,?,?,?,?)',
                [(self.core.service(), other, 'update', 'other', '{}') for _ in range(301)])
        self.assertEqual(len(self.core.state()['events']), 300)
        scoped = self.core.state(work_key=key)
        self.assertEqual([row['work_key'] for row in scoped['active']], [key])
        self.assertTrue(scoped['events'])
        self.assertTrue(all(row['followup_id'] == selected['id'] for row in scoped['events']))

    def test_legacy_schema_gets_account_identity_column(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'web.sqlite3'
            db = sqlite3.connect(path)
            try:
                db.executescript('''
                    CREATE TABLE followups (
                        id INTEGER PRIMARY KEY, service TEXT NOT NULL, account TEXT NOT NULL,
                        path TEXT NOT NULL, work_key TEXT NOT NULL, status TEXT NOT NULL,
                        payload TEXT NOT NULL, UNIQUE(service,account,path));
                    CREATE TABLE followup_events (
                        id INTEGER PRIMARY KEY, service TEXT NOT NULL, followup_id INTEGER NOT NULL,
                        kind TEXT NOT NULL, title TEXT NOT NULL, detail TEXT NOT NULL,
                        created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')));
                ''')
                db.commit()
            finally:
                db.close()
            resources = Resources(path)
            core = Followups(path, self.credentials, resources, client_factory=lambda *_: self.client)
            with closing(core.connect()) as db:
                columns = {row['name'] for row in db.execute('PRAGMA table_info(followups)')}
            self.assertIn('account_fingerprint', columns)

    def state(self):
        return self.core.state()

    def test_gap_free_required_and_completed_is_checked_before_replacement(self):
        row = self.register(series_completed=True)
        self.client.snapshot['files'] = files(1, 3)
        self.core.check(row['id'])
        self.assertEqual(self.client.writes, [])
        self.assertEqual(self.state()['active'][0]['missing_episodes'], [2])
        self.client.snapshot['files'] = files(1, 2, 3)
        self.core.check(row['id'])
        self.assertEqual([w[0] for w in self.client.writes], ['remove'])
        self.assertEqual(len(self.state()['completed']), 1)
        self.assertEqual(self.client.tasks, [])
        self.assertEqual(self.state()['completed'][0]['episodes'], [1, 2, 3])

    def test_nonprimary_source_keeps_its_start_episode_across_replacement_and_refresh(self):
        old_url = self.client.task['shareurl']
        new_url = 'https://pan.quark.cn/s/new'
        self.resource = self.resources.save({
            'id': self.resource['id'], 'title': '示例剧', 'year': 2026, 'season': 1,
            'description': '1080p 连载中', 'source_links': [
                {'drive': 'quark', 'url': new_url},
                {'drive': 'quark', 'url': old_url, 'start_episode': 3}]})
        with self.assertRaisesRegex(ValueError, '起始集数'):
            self.register()
        self.client.tasks[0]['pattern'] = missing_pattern([], 1, start_episode=3)
        self.client.snapshot['files'] = []
        row = self.register(total_episodes=None)
        self.core.configure({'id': row['id'], 'series_completed': False, 'total_episodes': 6})
        self.assertEqual(self.state()['active'][0]['missing_episodes'], [3, 4, 5, 6])
        source_files = files(1, 2, 3, 4)
        source_files[0]['size'] = 0
        self.client.sources[new_url] = {'state': 'available', 'complete': True, 'files': source_files}
        self.core.check(row['id'])
        task = self.client.tasks[0]
        self.assertEqual(task['shareurl'], new_url)
        self.assertEqual(pattern_start_episode(task['pattern']), 3)
        self.assertFalse(re.search(task['pattern'], 'S01E02.mkv'))
        self.assertTrue(re.search(task['pattern'], 'S01E03.mkv'))
        self.client.snapshot['files'] = files(3, 4)
        self.core.check(row['id'])
        no_matches = self.client.tasks[0]['pattern']
        self.assertEqual(pattern_start_episode(no_matches), 3)
        self.assertFalse(re.search(no_matches, 'S01E02.mkv'))
        self.client.sources[new_url]['files'].extend(files(5))
        self.core.check(row['id'])
        refreshed = self.client.tasks[0]['pattern']
        self.assertFalse(re.search(refreshed, 'S01E02.mkv'))
        self.assertFalse(re.search(refreshed, 'S01E03.mkv'))
        self.assertTrue(re.search(refreshed, 'S01E05.mkv'))
        self.core.configure({'id': row['id'], 'series_completed': True, 'total_episodes': 4})
        self.client.sources[new_url]['state'] = 'invalid'
        self.core.check(row['id'])
        self.assertEqual(self.state()['active'][0]['missing_episodes'], [])
        self.assertEqual(len(self.client.tasks), 1)
        self.client.snapshot['files'] = files(1, 2, 3, 4)
        self.core.check(row['id'])
        self.assertEqual(len(self.state()['completed']), 1)

    def test_metadata_claim_without_confirmation_never_removes(self):
        row = self.register()
        self.client.snapshot['files'] = files(1, 2, 3)
        self.core.check(row['id'])
        self.assertEqual(self.client.writes, [])
        self.assertEqual(self.state()['active'][0]['status'], 'waiting_source')
        self.assertEqual(self.state()['active'][0]['state']['actions'], ['search_source'])

    def test_rebind_accepts_changed_start_only_when_confirmed_in_current_registration(self):
        row = self.register()
        self.client.tasks[0]['pattern'] = missing_pattern([], 1, start_episode=2)
        payload = {'id': row['id'], 'task_key': task_key(self.client.tasks[0])}
        with self.assertRaisesRegex(ValueError, '起始集数'):
            self.core.rebind(payload)
        self.resources.save({'id': self.resource['id'], 'title': '示例剧', 'year': 2026, 'season': 1,
                             'description': '1080p 连载中',
                             'source_links': [{'drive': 'quark', 'url': self.client.task['shareurl'], 'start_episode': 2}]})
        self.assertTrue(self.core.rebind(payload)['rebound'])
        active, = self.state()['active']
        self.assertEqual(active['start_episode'], 2)
        self.assertEqual(active['missing_episodes'], [2, 3])

    def test_repair_respects_later_start_on_registered_backup_source(self):
        row = self.register()
        url = 'https://pan.quark.cn/s/backup'
        self.resources.save({'title': '示例剧', 'year': 2026, 'season': 1, 'description': '1080p 连载中',
                             'source_links': [{'drive': 'quark', 'url': url, 'start_episode': 5}]})
        self.core.replacement_searcher = lambda _: [{'title': '示例剧', 'quark_url': url, 'description': '1080p 连载中'}]
        self.client.sources[url] = {'state': 'available', 'complete': True, 'files': files(3, 5)}
        self.core.check(row['id'])
        self.assertEqual(self.client.writes, [])

    def test_new_episode_event_is_emitted_when_existing_file_is_renamed(self):
        row = self.register()
        self.core.check(row['id'])
        self.client.snapshot['files'] = [
            {'fid': '1', 'name': 'S01E01.mkv', 'path': 'S01E01.mkv', 'size': 100},
            {'fid': '2', 'name': 'S01E03.mkv', 'path': 'S01E03.mkv', 'size': 100},
        ]
        self.core.check(row['id'])
        updates = [event for event in self.state()['events'] if event['kind'] == 'update']
        self.assertEqual(len(updates), 1)
        self.assertEqual(updates[0]['detail']['episodes'], [3])

    def test_new_file_id_quality_and_unrelated_extras_do_not_announce_an_existing_issue(self):
        row = self.register(total_episodes=12)
        self.client.sources[self.client.task['shareurl']] = {'state': 'available', 'complete': True, 'files': []}
        def clip(fid, name):
            return {'fid': fid, 'name': name, 'path': name, 'size': 100}
        entries = [clip('a', '第8期上.mp4')]
        self.client.snapshot['files'] = entries
        self.core.check(row['id'])
        entries.extend([clip('b', '第8期上.4K.mkv'), clip('c', '花絮第9期.mp4'), clip('d', '另一部节目第9期上.mp4')])
        self.core.check(row['id'])
        self.assertFalse(any(e['kind'] == 'update' for e in self.state()['events']))
        entries.append(clip('e', '第8期下.mp4'))
        self.core.check(row['id'])
        updates = [e['detail'] for e in self.state()['events'] if e['kind'] == 'update']
        self.assertEqual([u['files'] for u in updates], [['第8期下.mp4']])

    def test_replacement_preserves_path_and_excludes_existing_episodes(self):
        row = self.register()
        new_url = 'https://pan.quark.cn/s/new'
        self.resources.save({'title': '示例剧', 'year': 2026, 'season': 1,
            'description': '1080p 更新至3集 共3集', 'quark_url': new_url, 'quark_folder': '另一个名字'})
        self.client.sources[new_url] = {'state': 'available', 'complete': True, 'files': files(1, 2, 3)}
        self.core.check(row['id'])
        task = self.client.tasks[0]
        self.assertEqual(task['shareurl'], new_url)
        self.assertEqual(task['savepath'], '/影视/原名')
        self.assertFalse(re.search(task['pattern'], 'E01.mp4'))
        self.assertTrue(re.search(task['pattern'], 'S01E03.mkv'))
        self.assertFalse(re.search(task['pattern'], 'S01E04.mkv'))
        self.assertEqual(task['update_subdir'], '(?!)')
        self.client.sources[new_url]['files'] = files(1, 2, 3, 4)
        self.client.snapshot['files'] = files(1, 2, 3)
        self.core.check(row['id'])
        self.assertFalse(re.search(self.client.tasks[0]['pattern'], 'S01E03.mkv'))
        updates = [e for e in self.state()['events'] if e['kind'] == 'update']
        self.assertEqual(updates[0]['detail']['episodes'], [3])
        self.core.check(row['id'])
        self.assertEqual(len([e for e in self.state()['events'] if e['kind'] == 'update']), 1)

    def test_partial_snapshots_and_transient_share_failures_never_mutate(self):
        row = self.register(series_completed=True)
        self.client.snapshot.update(complete=False, files=files(1, 2, 3))
        self.core.check(row['id'])
        self.assertEqual(self.client.writes, [])
        self.client.snapshot.update(complete=True, files=files(1, 2, 3))
        self.client.sources[self.client.task['shareurl']]['state'] = 'unavailable'
        self.core.check(row['id'])
        self.assertEqual(self.client.writes, [])
        self.assertEqual(len(self.state()['completed']), 0)

    def test_other_season_and_unknown_nested_files_cannot_prove_completeness(self):
        row = self.register(series_completed=True)
        for prefix in ['Show.S02.', 'Show.Season 2.', '第2季.']:
            self.client.snapshot['files'] = [{'fid': str(n), 'name': f'{prefix}E{n:02}.mkv', 'path': f'{prefix}E{n:02}.mkv', 'size': 100} for n in range(1, 4)]
            self.core.check(row['id'])
            self.assertEqual(self.client.writes, [], prefix)
        for parent in ['S02', 'Extras', '花絮', 'Unknown']:
            self.client.snapshot['files'] = [{**f, 'name': f'E{n:02}.mkv', 'path': f'/影视/原名/{parent}/E{n:02}.mkv'} for n, f in enumerate(files(1, 2, 3), 1)]
            self.core.check(row['id'])
            self.assertEqual(self.client.writes, [], parent)
        self.client.snapshot['files'] = [{**f, 'path': '/影视/原名/S01/' + f['name']} for f in files(1, 2, 3)]
        self.core.check(row['id'])
        self.assertEqual(self.client.writes[0][0], 'remove')

    def test_available_source_clears_stale_ban_without_overwriting_original_filter(self):
        row = self.register()
        self.client.tasks[0]['shareurl_ban'] = 'expired'
        self.client.sources[self.client.task['shareurl']] = {'state': 'available', 'complete': True, 'files': files(1, 2)}
        self.core.check(row['id'])
        self.assertNotIn('shareurl_ban', self.client.tasks[0])
        self.assertEqual(self.client.tasks[0]['pattern'], '.*')

    def test_changed_connection_during_pending_reconciliation_never_archives(self):
        row = self.register(series_completed=True)
        self.client.snapshot['files'] = files(1, 2, 3)
        self.client.unknown = True
        self.core.check(row['id'])
        calls = []
        def changing_credentials():
            calls.append(1)
            return ('http://fixture', 'fixture') if len(calls) == 1 else ('http://other', 'other')
        self.core.credentials = changing_credentials
        self.core.check(row['id'])
        self.core.credentials = self.credentials
        self.assertEqual(self.state()['completed'], [])
        self.assertEqual(len(self.client.writes), 1)

    def test_duplicate_versions_of_same_missing_episode_are_not_selected(self):
        row = self.register()
        url = 'https://pan.quark.cn/s/ambiguous'
        self.resources.save({'title': '示例剧', 'year': 2026, 'season': 1, 'description': '1080p 共3集 更新至3集', 'quark_url': url})
        self.client.sources[url] = {'state': 'available', 'complete': True, 'files': [
            {'fid': str(i), 'name': name, 'path': name, 'size': 100}
            for i, name in enumerate(['S01E03.1080p.H264.mkv', 'S01E03.1080p.H265.mkv'])]}
        self.core.check(row['id'])
        self.assertEqual(self.client.writes, [])

    def test_second_task_added_to_same_directory_blocks_automation(self):
        row = self.register(series_completed=True)
        self.client.tasks.append({**self.client.task, 'taskname': 'other', 'savepath': '/影视//原名/'})
        self.client.snapshot['files'] = files(1, 2, 3)
        self.core.check(row['id'])
        self.assertEqual(self.client.writes, [])
        self.assertEqual(self.state()['active'][0]['status'], 'needs_review')
        self.assertEqual(self.state()['active'][0]['state']['actions'], ['review'])

    def test_finished_confirmation_can_be_changed_after_registration(self):
        row = self.register()
        self.core.configure({'id': row['id'], 'series_completed': True, 'total_episodes': 3})
        self.client.snapshot['files'] = files(1, 2, 3)
        self.core.check(row['id'])
        self.assertEqual(len(self.state()['completed']), 1)
        self.assertNotIn('shareurl', str(self.state()))

    def test_dual_drive_completion_is_independent(self):
        resource = self.resources.save({'title': '示例剧', 'year': 2026, 'season': 1,
            'description': '1080p 共3集', 'quark_url': self.client.task['shareurl'], 'baidu_url': 'https://pan.baidu.com/s/baidu'})
        baidu_task = {**self.client.task, 'account_name': 'b', 'shareurl': resource['baidu_url']}
        self.client.tasks.append(baidu_task)
        original_read = self.client.read_data
        self.client.read_data = lambda: {**original_read(), 'accounts': [
            {'name': 'q', 'drive_type': 'quark', 'enabled': True}, {'name': 'b', 'drive_type': 'baidu', 'enabled': True}]}
        def snapshot(account, path):
            return {'account_name': account, 'drive_type': 'quark' if account == 'q' else 'baidu', 'complete': True,
                    'files': [{**f, 'path': path+'/'+f['name']} for f in files(*(range(1, 4) if account == 'q' else range(1, 3)))]}
        self.client.followup_snapshot = snapshot
        self.client.sources[resource['baidu_url']] = {'state': 'invalid', 'complete': False, 'files': []}
        first = self.core.register({'resource_id': resource['id'], 'task_index': 0, 'task_key': task_key(self.client.tasks[0]), 'series_completed': True, 'total_episodes': 3})
        second = self.core.register({'resource_id': resource['id'], 'task_index': 1, 'task_key': task_key(baidu_task), 'series_completed': True, 'total_episodes': 3})
        self.core.check(first['id'])
        self.core.check(second['id'])
        self.assertEqual([r['drive'] for r in self.state()['completed']], ['quark'])
        self.assertEqual(self.state()['active'][0]['drive'], 'baidu')
        self.assertEqual(self.state()['active'][0]['missing_episodes'], [3])

    def test_later_source_updates_refresh_exact_filename_allowlist(self):
        row = self.register(total_episodes=4)
        url = 'https://pan.quark.cn/s/future'
        self.resources.save({'title': '示例剧', 'year': 2026, 'season': 1, 'description': '1080p 共4集 更新至3集', 'quark_url': url})
        self.client.sources[url] = {'state': 'available', 'complete': True, 'files': files(1, 2, 3)}
        self.core.check(row['id'])
        self.assertFalse(re.search(self.client.tasks[0]['pattern'], 'S01E04.mkv'))
        self.client.sources[url]['files'] = files(1, 2, 3, 4)
        self.core.check(row['id'])
        self.assertTrue(re.search(self.client.tasks[0]['pattern'], 'S01E04.mkv'))
        self.assertFalse(re.search(self.client.tasks[0]['pattern'], 'S01E04.other-version.mkv'))

    def test_restart_reconciles_unknown_removal_without_second_write(self):
        row = self.register(series_completed=True)
        self.client.snapshot['files'] = files(1, 2, 3)
        self.client.unknown = True
        self.core.check(row['id'])
        self.assertEqual(len(self.client.writes), 1)
        reopened = Followups(self.path, self.credentials, self.resources, client_factory=lambda *_: self.client)
        reopened.check(row['id'])
        self.assertEqual(len(self.client.writes), 1)
        self.assertEqual(len(reopened.state()['completed']), 1)

    def test_unknown_replacement_accepts_only_upstream_ban_change_without_repeating_write(self):
        row = self.register()
        url = 'https://pan.quark.cn/s/new'
        self.resources.save({'title': '示例剧', 'year': 2026, 'season': 1, 'description': '1080p 共3集 更新至3集', 'quark_url': url})
        self.client.sources[url] = {'state': 'available', 'complete': True, 'files': files(1, 2, 3)}
        self.client.unknown = True
        self.core.check(row['id'])
        self.client.tasks[0]['shareurl_ban'] = 'upstream marked after replacement'
        self.core.check(row['id'])
        self.assertEqual(len(self.client.writes), 1)
        self.assertEqual(self.state()['active'][0]['status'], 'active')

    def test_changed_remote_task_and_connection_never_write(self):
        row = self.register(series_completed=True)
        self.client.tasks[0]['savepath'] = '/elsewhere'
        self.client.snapshot['files'] = files(1, 2, 3)
        self.core.check(row['id'])
        self.assertEqual(self.client.writes, [])
        self.assertEqual(self.state()['active'][0]['status'], 'needs_review')
        other = Followups(self.path, lambda: ('http://other', 'other'), self.resources, client_factory=lambda *_: self.client)
        self.assertEqual(other.state()['active'], [])
        with self.assertRaises(ValueError):
            other.check(row['id'])

    def test_changed_account_identity_pauses_without_reading_or_mutating(self):
        row = self.register()
        calls = []
        original_snapshot = self.client.followup_snapshot
        original_source = self.client.followup_source
        original_mutate = self.client.followup_mutate
        self.client.followup_snapshot = lambda *args: (calls.append('snapshot'), original_snapshot(*args))[1]
        self.client.followup_source = lambda *args: (calls.append('source'), original_source(*args))[1]
        self.client.followup_mutate = lambda *args: (calls.append('mutate'), original_mutate(*args))[1]
        original_read = self.client.read_data
        self.client.read_data = lambda: {
            **original_read(),
            'accounts': [{'name': 'q', 'drive_type': 'quark', 'enabled': True, 'cookie': 'CHANGED'}],
        }

        self.core.check(row['id'])
        state = self.state()['active'][0]
        self.assertEqual(state['status'], 'needs_review')
        self.assertIn('身份已变化', state['message'])
        self.assertEqual(calls, [])
        self.assertNotIn('account_fingerprint', str(self.core.state()))

    def test_registration_requires_exact_resource_link_unique_path_and_identity(self):
        self.register()
        with self.assertRaises(ValueError):
            self.register()
        self.client.tasks[0]['shareurl'] = 'https://pan.quark.cn/s/unrelated'
        with self.assertRaises(ValueError):
            self.register()

    def test_nested_source_is_not_handed_to_whole_folder_saver(self):
        row = self.register()
        new_url = 'https://pan.quark.cn/s/nested'
        self.resources.save({'title': '示例剧', 'year': 2026, 'season': 1,
            'description': '1080p 共3集 更新至3集', 'quark_url': new_url})
        self.client.sources[new_url] = {'state': 'available', 'complete': True,
            'files': [{**f, 'path': '子目录/' + f['name']} for f in files(3)]}
        self.core.check(row['id'])
        self.assertEqual(self.client.writes, [])


if __name__ == '__main__':
    unittest.main()
