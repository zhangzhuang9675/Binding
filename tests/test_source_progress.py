import unittest

from film_share.source_progress import extract_source_progress


class SourceProgressTests(unittest.TestCase):
    def extract(self, paths=(), *, resource=None, trusted=False, **fields):
        files = [dict(name=path.rsplit('/', 1)[-1], path=path, size=1024) for path in paths]
        return extract_source_progress(resource or {'title': '登记片名2026', 'season': 1},
                                       dict({'state': 'available', 'complete': True, 'files': files}, **fields),
                                       trusted_registration_source=trusted)

    def test_explicit_chinese_episode_files_and_actual_range(self):
        result = self.extract(['登记片名（2026）/第八集.mkv', '登记片名/第10集.mp4', '登记片名/第8集.mp4'],
                              title='登记片名（2026） 共24集')
        self.assertEqual(result, dict(latest_episode=10, total_episodes=24, unit='集', description='共24集'))

    def test_labels_and_trusted_description_are_independent_of_file_count(self):
        result = self.extract(labels=['登记片名 全二十四集'], description='正在连载。\n更新至第十三集，4K。')
        self.assertEqual((result['latest_episode'], result['total_episodes'], result['description']),
                         (13, 24, '更新至第13集，共24集'))
        result = self.extract(labels=['全24集'])
        self.assertIsNone(result['latest_episode'])
        self.assertEqual(result['total_episodes'], 24)
        result = self.extract(labels=['登记片名 更新至第8集 全24集'])
        self.assertEqual((result['latest_episode'], result['total_episodes']), (8, 24))

    def test_numeric_and_short_episode_formats_require_title_and_season(self):
        paths = ['01-4K.高码率.mkv', '02 4K高码率.mp4', '03.1080p.mkv', 'S01E04_4K_60fps.mp4',
                 '2026.mp4', '1080p.mkv', '720.mp4', '01-99.mkv', 'EP98预告.mp4']
        self.assertEqual(self.extract(paths, labels=['登记片名 4K'])['latest_episode'], 4)
        self.assertIsNone(self.extract(paths)['latest_episode'])
        self.assertIsNone(self.extract(paths[:3], resource={'title': '登记片名'}, labels=['登记片名'])['latest_episode'])
        self.assertEqual(self.extract(paths, resource={'title': '登记片名'}, labels=['登记片名 第一季'])['latest_episode'], 4)
        self.assertIsNone(self.extract(['登记片名第9集.mp4'], labels=['登记片名 第二季'])['latest_episode'])

    def test_variety_parts_versions_and_extras(self):
        result = self.extract(['2026.11.21-第8期上.mp4', '2026.11.21-第八期下.mkv',
                               '2026.11.28-第9期纯享.mp4', '2026.11.29-第9期超前看.mp4',
                               '第9期加更.mp4', '花絮/第10期.mp4', '第11期上.txt'],
                              resource={'title':'综艺节目'}, labels=['综艺节目 共十二期'])
        self.assertEqual((result['latest_episode'], result['total_episodes'], result['unit']), (8, 12, '期'))

    def test_excludes_other_titles_seasons_tails_packs_and_invalid_entries(self):
        result = self.extract(['其他作品/第99集.mp4', '其他作品第100集.mp4', '登记片名/S02/第98集.mp4',
                               '登记片名番外/第97集.mp4', '第1至第95集.mkv', '第1集-94集.mkv',
                               '外传字幕/第93集.srt', '样片/第9集.mkv', '登记片名/第一季/第05集.mp4'])
        self.assertEqual(result['latest_episode'], 5)
        for snap in [{'state':'invalid'}, {'complete': False}, {'files':[{'name':'第99集.mkv','path':'第1集.mkv'}]},
                     {'files':[{'name':'第99集.mkv','size':0}]}]:
            with self.subTest(snap=snap):
                self.assertTrue(all(v is None for v in self.extract(**snap).values()))

    def test_mixed_units_totals_and_negated_or_future_claims(self):
        mixed = self.extract(['第8期上.mp4', '第12集.mp4'])
        self.assertTrue(all(v is None for v in mixed.values()))
        inconsistent = self.extract(['第9集.mp4'], labels=['登记片名共8集','登记片名共24集'])
        self.assertEqual(inconsistent, dict(latest_episode=9, total_episodes=None, unit='集', description=None))
        self.assertTrue(all(v is None for v in self.extract(description='计划更新至第3集，尚未更新至第5集').values()))

    def test_foreign_share_headings_never_scope_untitled_files(self):
        self.assertTrue(all(v is None for v in self.extract(['第22集.mp4'], title='其他节目的第二季',
                                                             description='共100集').values()))
        rows = self.extract(['其他剧/第99集.mp4', '第42集.mp4', '登记片名/第3集.mp4'], title='影视大礼包')
        self.assertEqual(rows['latest_episode'], 3)

    def test_keep_file_evidence_and_do_not_claim_a_stale_share_description(self):
        result = self.extract(['第8集.mp4'], description='更新至第6集，共7集')
        self.assertEqual(result, dict(latest_episode=8, total_episodes=None, unit='集', description=None))
        self.assertIsNone(self.extract(['第8集.mkv'], description='请见 https://example.invalid/')['description'])

    def test_trusted_single_root_allows_opaque_names_but_never_merges_different_seasons(self):
        paths = ['dengjipianming/01-4K.高码率.mp4', 'dengjipianming/02.1080P.mp4']
        self.assertIsNone(self.extract(paths, labels=['dengjipianming'])['latest_episode'])
        self.assertEqual(self.extract(paths, labels=['dengjipianming'], trusted=True)['latest_episode'], 2)
        ambiguous = self.extract(['special/S01/第14期.mp4', 'special/S02/第3期.mp4', 'special/第4期.mp4'],
                                 resource={'title': '节目名'}, labels=['special'], trusted=True)
        self.assertIsNone(ambiguous['latest_episode'])
        foreign = self.extract(['其他剧/第99集.mp4'], labels=['其他剧'], trusted=True)
        self.assertIsNone(foreign['latest_episode'])

    def test_extracts_explicit_non_numeric_notes_without_echoing_promotion_or_other_programmes(self):
        self.assertEqual(self.extract(description='连载中，每周五晚20:00更新，中文字幕')['note'],
                         '连载中，每周五晚20:00更新，中文字幕')
        self.assertIsNone(self.extract(description='《其他节目》已完结').get('note'))
        self.assertIsNone(self.extract(description='关注公众号，每周六更新，4K').get('note'))
