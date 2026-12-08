import unittest

from film_share.owned_progress import extract_owned_progress


class OwnedProgressTest(unittest.TestCase):
    root = '/剧集/示例'
    resource = {'title': '示例2026', 'season': 1}

    def row(self, name, size=100, root=None):
        return {'name': name.rsplit('/', 1)[-1], 'path': (root or self.root) + '/' + name, 'size': size}

    def progress(self, *names, root=None, resource=None):
        dest = root or self.root
        return extract_owned_progress(self.resource if resource is None else resource,
                                      {'complete': True, 'files': [self.row(s, root=dest) for s in names]}, dest)

    def test_series_count_gaps_quality_duplicates_and_other_seasons(self):
        result = self.progress('01-4K.高码率.mp4', 'S01E01.1080p.mp4', 'S01E03.mkv',
                               '第一季/第03集.mp4', '第二季/S02E16.mkv', '花絮/第42集.mp4',
                               '别的作品第78集.mkv', '别的作品/第92集.mp4')
        self.assertEqual(result, dict(unit='集', saved_count=2, latest=3, parts=[], season=1))

    def test_packed_quality_names_do_not_merge_quality_digits_into_episode(self):
        result = self.progress('034K.mp4', '032160p.mp4', '031080p.mp4', '08.mp4')
        self.assertEqual((result['saved_count'], result['latest']), (2, 8))

    def test_variety_dates_extras_and_parts(self):
        result = self.progress('2026.11.20-第七期下.mp4', '20261128 第8期（上）.mp4',
                               '2026.11.29_第八期下_4K.mkv', '第8期（下）.mp4',
                               '20261129.第九期上纯享.mp4', '第9期超前版.mkv',
                               '第8期加更.mp4', '先导片下.mp4', '花絮/第99期.mp4',
                               resource={'title': '综艺'}, root='/综艺/示例 第四季')
        self.assertEqual(result, dict(unit='期', saved_count=2, latest=8, parts=['上', '下'], season=4))

    def test_parts_only_from_the_latest_issue(self):
        result = self.progress('第2期下.mp4', '第3期上.mp4', '第3期 中篇.mp4', '第3期下班路上.mp4')
        self.assertEqual(result['parts'], ['上', '中'])
        result = self.progress('第3期下旬.mp4')
        self.assertEqual(result['parts'], [])

    def test_explicit_combined_parts_and_episode_folder(self):
        self.assertEqual(self.progress('第2集（上中下）.mp4')['parts'], ['上', '中', '下'])
        result = self.progress('第8期/上-4K.mp4', '第8期/下集.mkv')
        self.assertEqual((result['unit'], result['latest'], result['parts']), ('期', 8, ['上', '下']))
        self.assertIsNone(self.progress('第8期/第9期下.mp4'))

    def test_ranges_packs_totals_and_promotional_files_are_not_saved_episodes(self):
        result = self.progress('第1集.mp4', '第1-8集.mp4', 'S01E02-E09.mkv', '第9集合集.mp4',
                               'S01E12E13.mkv', '共9集.mp4', '03-08.mp4', '加更第10集.mp4')
        self.assertEqual((result['saved_count'], result['latest']), (1, 1))

    def test_season_must_be_unambiguous(self):
        self.assertIsNone(self.progress('第一季/第1集.mp4', '第二季/第3集.mp4', resource={'title': '示例'}))
        self.assertIsNone(self.progress('S02E03.mkv', root='/示例第二季'))
        self.assertIsNone(self.progress('第一季/第1集.mp4', '第10集.mp4', resource={'title': '示例'}))

    def test_uninterpretable_video_cannot_prove_a_count_or_erase_a_value(self):
        for names in [('20261128.mp4',), ('2026.11.29 下.mp4',), ('蓝光.mp4',),
                      ('第3期.mp4', '模糊文件.mp4'), ('第3期.mp4', '第8集.mp4')]:
            with self.subTest(names=names):
                self.assertIsNone(self.progress(*names))
        self.assertIsNone(extract_owned_progress(self.resource, {'complete': True, 'files': [self.row('03.mkv', 0)]}, self.root))

    def test_only_verified_empty_directory_yields_zero(self):
        self.assertEqual(self.progress(), dict(unit=None, saved_count=0, latest=None, parts=[], season=1))
        for snap in ({'complete': False, 'files': []}, {'complete': True}, {'files': []},
                     {'complete': True, 'files': [None]}, {'complete': True, 'files': [self.row('说明.txt')]}):
            with self.subTest(snap=snap):
                self.assertIsNone(extract_owned_progress(self.resource, snap, self.root))

    def test_root_boundary_is_checked_before_using_any_rows(self):
        for path in ('/剧集/示例2/03.mp4', '/剧集/示例/../03.mp4', '/剧集/示例//03.mp4',
                     '/剧集/示例/x\\03.mp4', '/剧集/示例/other.mp4', 'relative/03.mp4'):
            snap = {'complete': True, 'files': [self.row('01.mp4'), dict(name='03.mp4', path=path, size=10)]}
            with self.subTest(path=path):
                self.assertIsNone(extract_owned_progress(self.resource, snap, self.root))
        self.assertIsNone(extract_owned_progress(self.resource, {'complete': True, 'files': []}, '/'))

