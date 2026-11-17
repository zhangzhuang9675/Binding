import copy
import json
import tempfile
import unittest
from pathlib import Path

from film_share.followup import Followups, task_key
from film_share.resources import Resources


def files(*numbers):
    return [{'fid': str(number), 'name': f'S01E{number:02}.mkv',
             'path': f'S01E{number:02}.mkv', 'size': 100} for number in numbers]


class ReplacementClient:
    def __init__(self):
        self.task = {'taskname': '示例', 'account_name': 'q', 'savepath': '/影视/示例剧',
                     'shareurl': 'https://pan.quark.cn/s/old-online', 'pattern': '.*',
                     'replace': '', 'update_subdir': '.*', 'update_subdir_resave_mode': False}
        self.tasks = [copy.deepcopy(self.task)]
        self.snapshot = {'complete': True, 'files': files(1, 2),
                         'account_name': 'q', 'drive_type': 'quark'}
        self.sources = {
            self.task['shareurl']: {'state': 'invalid', 'complete': True, 'files': []},
        }
        self.writes = []

    def followup_capabilities(self):
        return True

    def read_data(self):
        return {'accounts': [{'name': 'q', 'drive_type': 'quark', 'enabled': True}],
                'tasklist': copy.deepcopy(self.tasks)}

    def followup_snapshot(self, account, path):
        snapshot = copy.deepcopy(self.snapshot)
        for entry in snapshot['files']:
            entry['path'] = path + '/' + entry['name']
        return snapshot

    def followup_source(self, account, url):
        return copy.deepcopy(self.sources.get(url, {'state': 'unavailable', 'complete': False, 'files': []}))

    def followup_mutate(self, expected, action, replacement=None):
        self.writes.append((action, copy.deepcopy(expected), copy.deepcopy(replacement)))
        index = self.tasks.index(expected)
        self.tasks[index] = {**expected, **(replacement or {})}
        self.tasks[index].pop('shareurl_ban', None)
        return {'success': True}


class OnlineReplacementTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'web.sqlite3'
        self.resources = Resources(self.path)
        self.resource = self.resources.save({
            'title': '示例剧', 'year': 2026, 'season': 1,
            'description': '1080p 连载中 共3集 更新至2集',
            'quark_url': 'https://pan.quark.cn/s/old-online',
            'quark_folder': '示例剧',
        })
        self.client = ReplacementClient()
        self.credentials = lambda: ('http://fixture', 'fixture')

    def register(self, searcher):
        core = Followups(
            self.path, self.credentials, self.resources,
            client_factory=lambda *_: self.client,
            replacement_searcher=searcher,
        )
        return core, core.register({
            'resource_id': self.resource['id'], 'task_index': 0,
            'task_key': task_key(self.client.tasks[0]),
            'series_completed': False, 'total_episodes': 3,
        })

    def test_invalid_source_uses_fresh_online_candidate_and_keeps_destination(self):
        url = 'https://pan.quark.cn/s/fresh-online'
        self.client.sources[url] = {'state': 'available', 'complete': True, 'files': files(3)}
        calls = []

        def searcher(row):
            calls.append(row['title'])
            return [{
                'title': '示例剧', 'description': '1080p 连载中 共3集 更新至3集',
                'cloud_links': [url], 'cloud_type': 'quark',
                'source_id': 'configured-search', 'source_name': 'Configured search',
                'url': 'https://source.example/fresh-online',
            }]

        core, row = self.register(searcher)
        core.check(row['id'])

        self.assertEqual(calls, ['示例剧'])
        self.assertEqual(self.client.writes[0][0], 'replace')
        self.assertEqual(self.client.writes[0][2]['shareurl'], url)
        self.assertEqual(self.client.writes[0][2]['update_subdir'], '(?!)')
        self.assertEqual(self.client.tasks[0]['savepath'], '/影视/示例剧')
        repairs = core.state()['active'][0]['source_repairs']
        self.assertEqual(repairs[0]['candidate_source_url'], url)
        self.assertIsNone(repairs[0]['candidate_resource_id'])
        self.assertEqual(repairs[0]['result'], 'source_replaced')

    def test_zero_size_candidate_is_not_verified_for_automatic_replacement(self):
        url = 'https://pan.quark.cn/s/zero-size'
        invalid = files(3)
        invalid[0]['size'] = 0
        self.client.sources[url] = {'state': 'available', 'complete': True, 'files': invalid}

        core, row = self.register(lambda _row: [{
            'title': '示例剧', 'description': '1080p 连载中 共3集 更新至3集',
            'cloud_links': [url], 'cloud_type': 'quark',
            'source_id': 'configured-search',
        }])
        core.check(row['id'])

        self.assertEqual(self.client.writes, [])
        current = core.state()['active'][0]
        self.assertEqual(current['status'], 'waiting_source')
        candidates = current['source_repairs'][0]['candidate_summary']['candidates']
        self.assertEqual(candidates[0]['failure_code'], 'candidate_progress_unclear')

    def test_share_identity_keeps_different_access_codes_distinct(self):
        self.assertNotEqual(
            Followups._candidate_identity('https://pan.quark.cn/s/same?pwd=1111'),
            Followups._candidate_identity('https://pan.quark.cn/s/same?pwd=2222'))

    def test_share_identity_keeps_different_selected_folders_distinct(self):
        self.assertNotEqual(
            Followups._candidate_identity('https://pan.quark.cn/s/same?pwd=1111#list/share/folder-a'),
            Followups._candidate_identity('https://pan.quark.cn/s/same?pwd=1111#list/share/folder-b'))

    def test_candidate_title_accepts_common_episode_suffix(self):
        row = {'title': '示例剧', 'year': 2026, 'season': 1}
        self.assertTrue(Followups._candidate_matches(
            row, {'title': '示例剧S01E03', 'description': ''}))
        self.assertTrue(Followups._candidate_matches(
            row, {'title': '示例剧E03', 'description': ''}))

    def test_online_candidate_with_ambiguous_identity_stays_waiting(self):
        url = 'https://pan.quark.cn/s/wrong-online'
        self.client.sources[url] = {'state': 'available', 'complete': True, 'files': files(3)}
        core, row = self.register(lambda _row: [{
            'title': '完全不同的剧', 'description': '1080p 共3集',
            'cloud_links': [url], 'cloud_type': 'quark',
            'source_id': 'configured-search', 'url': 'https://source.example/wrong-online',
        }])

        core.check(row['id'])

        self.assertEqual(self.client.writes, [])
        self.assertEqual(core.state()['active'][0]['status'], 'waiting_source')
        repair = core.state()['active'][0]['source_repairs'][0]
        self.assertEqual(repair['result'], 'waiting_source')
        self.assertEqual(repair['failure_code'], 'no_candidate')

    def test_multiple_verified_online_candidates_never_choose_first(self):
        urls = ['https://pan.quark.cn/s/first-online', 'https://pan.quark.cn/s/second-online']
        for url in urls:
            self.client.sources[url] = {'state': 'available', 'complete': True, 'files': files(3)}
        calls = []
        def searcher(_row):
            calls.append(1)
            return [
            {'title': '示例剧', 'description': '1080p 共3集', 'cloud_links': [url],
             'cloud_type': 'quark', 'source_id': 'configured-search'} for url in urls
            ]
        core, row = self.register(searcher)

        core.check(row['id'])
        core.check(row['id'])

        self.assertEqual(self.client.writes, [])
        self.assertEqual(calls, [1])
        current = core.state()['active'][0]
        self.assertEqual(current['status'], 'needs_review')
        repair = current['source_repairs'][0]
        self.assertEqual(repair['failure_code'], 'multiple_candidates')
        self.assertEqual({item['candidate_source_url'] for item in repair['candidate_summary']['candidates']}, set(urls))
        core.check(row['id'], force_repair=True)
        self.assertEqual(calls, [1, 1])
        self.assertEqual(self.client.writes, [])

    def test_malformed_candidate_is_recorded_and_search_is_cooled_down(self):
        calls = []

        def searcher(_row):
            calls.append(1)
            return [{'title': '示例剧', 'cloud_links': ['https://pan.quark.cn/s/malformed'],
                     'cloud_type': 'quark'}]

        core, row = self.register(searcher)
        core.check(row['id'])
        core.check(row['id'])

        self.assertEqual(calls, [1])
        self.assertEqual(self.client.writes, [])
        self.assertEqual(core.state()['active'][0]['status'], 'waiting_source')
        repair = core.state()['active'][0]['source_repairs'][0]
        self.assertEqual(repair['candidate_summary']['search_attempted_at'].__class__, float)
        self.assertTrue(any(item['failure_code'] == 'quality_mismatch'
                            for item in repair['candidate_summary']['candidates']))

    def test_large_repair_evidence_stays_valid_and_keeps_cooldown(self):
        calls = []

        def searcher(_row):
            calls.append(1)
            return [{
                'title': '示例剧', 'description': '1080p 共3集',
                'cloud_links': ['https://pan.quark.cn/s/' + str(index) + 'x' * 3900],
                'cloud_type': 'quark', 'source_id': 'configured-search',
            } for index in range(50)]

        core, row = self.register(searcher)
        core.check(row['id'])
        core.check(row['id'])

        self.assertEqual(calls, [1])
        repair = core.state()['active'][0]['source_repairs'][0]
        self.assertIn('search_attempted_at', repair['candidate_summary'])
        self.assertEqual(repair['candidate_summary']['candidate_count'], 50)
        self.assertTrue(repair['candidate_summary']['candidates_truncated'])
        self.assertLess(len(json.dumps(repair['candidate_summary'], ensure_ascii=False)), 4000)

    def test_replacement_uses_current_formal_title_for_search_and_matching(self):
        url = 'https://pan.quark.cn/s/formal-title'
        self.client.sources[url] = {'state': 'available', 'complete': True, 'files': files(3)}
        calls = []

        def searcher(row):
            calls.append(row.get('_replacement_title'))
            return [{'title': '正式片名', 'description': '1080p 共3集',
                     'cloud_links': [url], 'cloud_type': 'quark'}]

        core = Followups(
            self.path, self.credentials, self.resources,
            client_factory=lambda *_: self.client,
            title_resolver=lambda *_args: '正式片名',
            replacement_searcher=searcher,
        )
        row = core.register({
            'resource_id': self.resource['id'], 'task_index': 0,
            'task_key': task_key(self.client.tasks[0]),
            'series_completed': False, 'total_episodes': 3,
        })
        core.check(row['id'])

        self.assertEqual(calls, ['正式片名'])
        self.assertEqual(self.client.writes[0][2]['shareurl'], url)


if __name__ == '__main__':
    unittest.main()
