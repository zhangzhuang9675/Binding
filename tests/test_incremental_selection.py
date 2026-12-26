import unittest

from film_share.incremental_selection import owned_instalments, select_missing_files


class IncrementalSelectionTests(unittest.TestCase):
    resource = {'title': '追更节目', 'season': 1}
    root = '/已存/追更节目'

    def snapshot(self, names, *, owned=False, **fields):
        rows = [{'name': p.rsplit('/', 1)[-1], 'path': self.root + '/' + p if owned else p,
                 'size': 1234, 'fid': str(i)} for i, p in enumerate(names)]
        return {'complete': True, 'files': rows, **fields}

    def select(self, sources, owned, **options):
        return select_missing_files(self.resource, self.snapshot(sources), self.snapshot(owned, owned=True),
                                    self.root, **options)

    def test_repaired_editions_count_once_and_keep_original_source_filename(self):
        names = [f'S01E{n:02}_4K.mkv' for n in range(1, 28)]
        repaired = [f'{n}-1080P（修复音画同步+字幕）.mp4' for n in (28, 29, 30)]
        stored = self.snapshot(names + repaired + ['29-4K.mkv'], owned=True)
        ids = owned_instalments(self.resource, stored, self.root)
        self.assertEqual([item[2] for item in ids], list(range(1, 31)))
        source = self.snapshot(['追更节目/' + name for name in repaired], labels=['追更节目'])
        self.assertEqual(select_missing_files(self.resource, source, stored, self.root), [])
        missing = select_missing_files(self.resource, source, self.snapshot(names, owned=True), self.root)
        self.assertEqual([row['name'] for row in missing], repaired)
        for name in ('28-29（修复字幕）.mp4', '30-1080P（修复字幕+其他作品）.mp4'):
            with self.subTest(name=name):
                self.assertIsNone(owned_instalments(self.resource, self.snapshot([name], owned=True), self.root))

    def test_counts_gaps_and_skips_existing_regardless_of_name_or_quality(self):
        result = self.select(['4K/01.mp4', '4K/02.mp4', '1080P/S01E02.mkv', '追更节目第3集.mp4',
                              '另一个节目第5集.mp4', '第二季/第6集.mp4', '花絮/第9集.mp4',
                              '追更节目/第十集预告.mp4', '第4集.srt', '全集-01至10集.mkv'],
                             ['第一季/S01E01.mkv', '第一季/第3集.mkv'])
        self.assertEqual([(r['path'], r['instalment']) for r in result],
                         [('1080P/S01E02.mkv', [1, '集', 2, []])])
        self.assertEqual(result[0]['fid'], '2')

    def test_latest_and_older_part_gaps_and_repeated_run(self):
        source = ['2026.11.29 第八期下.mp4', '第8期上.mp4', '第8期（下）4K.mkv', '第9期上.mp4',
                  '第4期/下.mp4', '第10期加更.mp4', '其他作品/第11期上.mp4']
        stored = ['第4期上.mp4', '第8期上.mp4', '第9期（上）.mkv']
        chosen = self.select(source, stored)
        self.assertEqual([r['instalment'] for r in chosen], [[1, '期', 4, ['下']], [1, '期', 8, ['下']]])
        self.assertEqual(self.select(source, stored + [r['path'] for r in chosen]), [])

    def test_existing_unnumbered_part_or_merged_parts_never_duplicate(self):
        source = ['第8期（上下）.mkv', '第8期.mp4', '第8期下.mp4', '第9期上.mp4', '第10期.mkv']
        chosen = self.select(source, ['第8期上.mp4', '第9期.mp4', '第10期中.mp4'])
        self.assertEqual([r['name'] for r in chosen], ['第8期下.mp4'])
        combined = self.select(['第8期（上下）.mp4', '第8期上.mkv', '第8期下.mkv'], [])
        self.assertEqual([r['instalment'] for r in combined], [[1, '期', 8, ['上', '下']]])

    def test_honors_source_and_manual_episode_filters_before_dedup(self):
        sources = [f'{q}/第{n}集.mp4' for n in range(1, 8) for q in ('4K', '1080p')]
        chosen = self.select(sources, ['第4集.mkv'], start_episode=3, episodes=[2, 3, 4, 6, 7],
                             total=6, source_filter=lambda r: r['path'].startswith('4K/'))
        self.assertEqual([r['path'] for r in chosen], ['4K/第3集.mp4', '4K/第6集.mp4'])
        self.assertEqual(self.select(sources, [], episodes='2-3'), [])

    def test_unreadable_malformed_or_uncertain_owned_snapshot_blocks_all(self):
        source = self.snapshot(['第2集.mp4'])
        stored = self.snapshot(['第1集.mp4'], owned=True)
        for snapshot in ({**stored, 'complete': False}, {'complete': True},
                         self.snapshot(['不明视频.mp4'], owned=True), self.snapshot(['第1至3集合辑.mp4'], owned=True),
                         self.snapshot(['第1期.mp4', '第2集.mp4'], owned=True),
                         self.snapshot(['../其他作品/第2集.mp4'], owned=True)):
            with self.subTest(snapshot=snapshot):
                self.assertEqual(select_missing_files(self.resource, source, snapshot, self.root), [])
                self.assertIsNone(owned_instalments(self.resource, snapshot, self.root))
        for bad in ({**source, 'complete': False}, {'state': 'unavailable', **source},
                    self.snapshot(['../第2集.mp4']), self.snapshot(['第2集.mp4', '第2集.mp4'])):
            self.assertEqual(select_missing_files(self.resource, bad, stored, self.root), [])

    def test_foreign_content_and_promotional_media_never_scheduled(self):
        source = self.snapshot(['第22集.mp4', '其他节目/S01E30.mp4', '追更节目/S01E03.mp4',
                                '追更节目/特辑/第99集.mp4', '另一个作品第91集.mp4', '未知海报.jpg'],
                               title='影视合辑')
        result = select_missing_files(self.resource, source, self.snapshot(['说明.txt'], owned=True), self.root)
        self.assertEqual([r['path'] for r in result], ['追更节目/S01E03.mp4'])
        self.assertEqual(self.select(['第5集.mp4', '第六集.mp4'], ['第6期.mp4']), [])

    def test_special_editions_without_episode_numbers_are_ignored_in_owned_inventory(self):
        stored = self.snapshot([
            "\u7b2c1\u671f.mp4",
            "2026-12-04 \u62a2\u9c9c\u7248\uff1a\u6253\u7834\u76f8\u5904\u6a21\u5f0f\uff1f\u5f20\u840c\u4e0d\u505a\u51b3\u5b9a\u5168\u542c\u9a6c\u5929\u5b87.mkv",
            "20261120.\u6c89\u6d78\u7248\u4e0b.mp4",
            "20261120.\u62a2\u9bae\u7248.mp4",
        ], owned=True)
        self.assertEqual(owned_instalments(self.resource, stored, self.root),
                         [[1, "\u671f", 1, []]])

    def test_multiple_seasons_and_unlabelled_items_cannot_be_combined(self):
        source = self.snapshot(['S03/E01.mp4', 'S04/E08.mp4', '第9集.mp4'])
        stored = self.snapshot([], owned=True)
        self.assertEqual(select_missing_files({'title': '追更节目'}, source, stored, self.root), [])
        chosen = select_missing_files({'title':'追更节目', 'season':4}, source, stored, self.root)
        self.assertEqual([r['path'] for r in chosen], ['S04/E08.mp4'])
        self.assertEqual(select_missing_files({'title':'追更节目'}, self.snapshot(['S04/E08.mp4']),
                                              self.snapshot(['01.mp4'], owned=True), self.root), [])

    def test_confirmed_season_recovers_mixed_bare_numbers_and_encoded_first_season_files(self):
        names = ['01.mp4', '02.4K.mp4', 'S01E03.2026.2160p.60fps.WEB-DL.DDP5.1.10bits.H.265.mkv']
        owned = self.snapshot(names, owned=True)
        self.assertIsNone(owned_instalments({'title': '追更节目'}, owned, self.root))
        self.assertEqual(owned_instalments(self.resource, owned, self.root),
                         [[1, '集', n, []] for n in (1, 2, 3)])
        self.assertEqual(self.select(['第1集.mp4', '第3集.mp4'], names), [])

    def test_concrete_share_wrapper_requires_work_evidence(self):
        sources = self.snapshot(['jm/第1集.mp4', 'jm/第2集.mp4', 'jm/第3集.mp4'], labels=['jm'])
        stored = self.snapshot(['第1集.mp4', '第2集.mp4'], owned=True)
        sources['files'][1]['size'] = stored['files'][1]['size'] = 3245
        chosen = select_missing_files(self.resource, sources, stored, self.root)
        self.assertEqual([r['name'] for r in chosen], ['第3集.mp4'])
        self.assertEqual(select_missing_files(self.resource, sources, self.snapshot([], owned=True), self.root), [])
        sources = self.snapshot(['其他节目/第1集.mp4', '其他节目/第2集.mp4', '其他节目/第3集.mp4'], labels=['其他节目'])
        self.assertEqual(select_missing_files(self.resource, sources, stored, self.root), [])

    def test_selected_wrapper_allows_transliterated_filenames_but_not_foreign_heading(self):
        resource = {'title': '后会友期'}
        root = '/已存/后会友期'
        wrapper = 'H丨hòu huì yǒu qī'

        def snapshot(names, *, owned=False, labels=()):
            return {'complete': True, 'labels': list(labels), 'files': [
                {'name': path.rsplit('/', 1)[-1],
                 'path': root + '/' + path if owned else path,
                 'size': 1234, 'fid': str(index)}
                for index, path in enumerate(names)
            ]}

        source = snapshot([
            f'{wrapper}/2026.12.01 第6期上.mp4',
            f'{wrapper}/第6期下.mp4',
            f'{wrapper}/H丨hòu huì yǒu qī 第7期上.mp4',
            f'{wrapper}/H丨hòu huì yǒu qī 第7期下.mp4',
            f'{wrapper}/H丨hòu huì yǒu qī 第8期上.mp4',
            f'{wrapper}/H丨hòu huì yǒu qī 第8期下.mp4',
        ], labels=[wrapper])
        stored = snapshot([
            '2026.12.01 第6期上.mp4',
            '第6期下.mp4',
        ], owned=True)
        chosen = select_missing_files(resource, source, stored, root, start_episode=7, total=8)
        self.assertEqual([row['instalment'] for row in chosen], [
            [None, '期', 7, ['上']], [None, '期', 7, ['下']],
            [None, '期', 8, ['上']], [None, '期', 8, ['下']],
        ])
        mixed = dict(source, labels=['其他作品', wrapper])
        self.assertEqual(select_missing_files(resource, mixed, stored, root, start_episode=7, total=8), [])

    def test_trusted_registration_source_accepts_new_obfuscated_wrapper_without_same_name(self):
        resource = {'title': '后会友期'}
        root = '/已存/后会友期'
        wrapper = 'H丨hòu huì yǒu qī'

        def snapshot(names, *, owned=False):
            return {'complete': True, 'labels': [wrapper], 'files': [
                {'name': path.rsplit('/', 1)[-1],
                 'path': root + '/' + path if owned else path,
                 'size': 1234, 'fid': str(index)}
                for index, path in enumerate(names)
            ]}

        source = snapshot([
            f'{wrapper}/H hòu huì yǒu qī 第7期上.mp4',
            f'{wrapper}/H hòu huì yǒu qī 第7期下.mp4',
        ])
        stored = snapshot(['第6期上.mp4', '第6期下.mp4'], owned=True)
        chosen = select_missing_files(
            resource, source, stored, root, start_episode=7, total=7,
            trusted_registration_source=True,
        )
        self.assertEqual([row['instalment'] for row in chosen], [
            [None, '期', 7, ['上']], [None, '期', 7, ['下']],
        ])
        mixed = dict(source, labels=['其他作品', wrapper])
        self.assertEqual(select_missing_files(
            resource, mixed, stored, root, start_episode=7, total=7,
            trusted_registration_source=True,
        ), [])

    def test_one_common_name_is_not_enough_to_prove_the_source_wrapper(self):
        for name in ('01.mp4', 'S01E01.mkv'):
            source = self.snapshot(['jm/' + name, 'jm/S01E02.mkv'], labels=['jm'])
            stored = self.snapshot([name], owned=True)
            self.assertEqual(select_missing_files(self.resource, source, stored, self.root), [])

    def test_dated_identical_file_inside_one_obfuscated_source_can_establish_scope(self):
        source = self.snapshot(['X-追丨剧/2026.11.28 第8期上-4K.mp4',
                                'X-追丨剧/2026.11.29 第8期下-4K.mp4'], labels=['X-追丨剧'])
        stored = self.snapshot(['2026.11.28 第8期上-4K.mp4'], owned=True)
        choice = select_missing_files(self.resource, source, stored, self.root)
        self.assertEqual([r['instalment'] for r in choice], [[1, '期', 8, ['下']]])
        stored['files'][0]['size'] += 1
        self.assertEqual(select_missing_files(self.resource, source, stored, self.root), [])

    def test_explicit_other_release_year_is_excluded_without_confusing_air_dates(self):
        resource = {**self.resource, 'year': 2026}
        source = self.snapshot(['追更节目(2025)/第7期下.mp4','追更节目(2026)/2027.01.01-第8期上.mp4',
                                '第9期混剪.mp4'])
        result = select_missing_files(resource, source, self.snapshot([], owned=True), self.root)
        self.assertEqual([r['instalment'] for r in result], [[1, '期', 8, ['上']]])
        different_edition = {**self.snapshot(['追更节目第8期上.mp4']), 'title': '追更节目(2025)'}
        self.assertEqual(select_missing_files(resource, different_edition, self.snapshot([], owned=True), self.root), [])

    def test_common_quality_spellings_preserve_covered_number(self):
        self.assertEqual(self.select(['第21集.mkv', '第25集.mkv'], ['21超清4K.mp4', '25-4K.高码卒.mp4']), [])
        self.assertEqual([r['instalment'] for r in self.select(['第26集.mp4'], ['21超清4K.mp4','25-4K.高码卒.mp4'])],
                         [[1, '集', 26, []]])

    def test_owned_file_identities_retain_actual_unit_and_parts(self):
        stored = self.snapshot(['第七期.mkv', '第八期上.mp4', '第8期上-4K.mp4', '第8期下.mp4'], owned=True)
        self.assertEqual(owned_instalments(self.resource, stored, self.root),
                         [[1, '期', 7, []], [1, '期', 8, ['上']], [1, '期', 8, ['下']]])

    def test_possible_translated_owned_release_blocks_only_its_number_and_is_not_verified_coverage(self):
        owned = ['Unverified.Title.S01E04.1080p.mkv', '第二季/Other.S02E03.mkv',
                 '其他剧/Another.S01E02.mkv', '花絮/Foreign.S01E01.mkv']
        source = [f'第{n}集.mp4' for n in range(1, 6)]
        self.assertEqual([r['name'] for r in self.select(source, owned)],
                         ['第1集.mp4', '第2集.mp4', '第3集.mp4', '第5集.mp4'])
        self.assertEqual(owned_instalments(self.resource, self.snapshot(owned, owned=True), self.root), [])
