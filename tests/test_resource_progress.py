import unittest

from film_share import resource_progress as progress


class ProgressTests(unittest.TestCase):
    def test_discovery_extracts_ongoing_and_counts(self):
        result = progress.analyze('示例剧 连载中 共24集 更新至第08集')
        self.assertEqual((result['series_status'], result['latest_episode'], result['total_episodes']), ('ongoing', 8, 24))
        self.assertEqual(result['recommendation'], 'watch')
        self.assertFalse(result['completion_verified'])

    def test_completed_series_with_partial_resource_still_needs_followup(self):
        result = progress.analyze('已完结 共24集，当前资源更新至12集')
        self.assertEqual(result['series_status'], 'completed')
        self.assertEqual(result['recommendation'], 'watch')

    def test_numeric_complete_claim_is_only_a_claim(self):
        result = progress.analyze('示例剧 24集全 1080P')
        self.assertEqual(result['latest_episode'], 24)
        self.assertEqual(result['total_episodes'], 24)
        self.assertEqual(result['recommendation'], 'once')
        self.assertFalse(result['completion_verified'])

    def test_unfinished_is_not_parsed_as_finished(self):
        result = progress.analyze('尚未完结 更新中 更至6集')
        self.assertEqual(result['series_status'], 'ongoing')
        self.assertEqual(result['recommendation'], 'watch')

    def test_unknown_and_unquantified_full_claim_require_review(self):
        for text in ['示例剧 2026 4K', '示例剧 全集', '全网首发 1080P', '第24集 预告']:
            with self.subTest(text=text):
                self.assertEqual(progress.analyze(text)['recommendation'], 'review')

    def test_conflicting_or_impossible_counts_require_review(self):
        for text in ['共12集 更新至15集', '共12集 共24集 更新至6集', '更新至6集 更新至8集', '连载中 已完结 共24集']:
            with self.subTest(text=text):
                self.assertEqual(progress.analyze(text)['recommendation'], 'review')

    def test_unverified_latest_equal_total_can_only_suggest_single_save(self):
        result = progress.analyze('共12集 更新至12集')
        self.assertEqual(result['recommendation'], 'once')
        self.assertEqual(result['series_status'], 'unknown')
        self.assertFalse(result['completion_verified'])

    def test_correction_overrides_conflicting_text_but_keeps_evidence(self):
        result = progress.analyze('共12集 更新至15集', {'total_episodes': 24, 'series_status': 'completed'})
        self.assertEqual(result['recommendation'], 'watch')
        self.assertEqual(result['total_episodes'], 24)
        self.assertEqual(result['evidence'], '共12集 更新至15集')
        self.assertTrue(result['corrected'])

    def test_rejects_invalid_corrections_and_unbounded_input(self):
        for correction in [{'latest_episode': True}, {'total_episodes': -1}, {'series_status': 'finished'}, {'extra': 1}, {'latest_episode': 100001}]:
            with self.subTest(correction=correction), self.assertRaises(ValueError):
                progress.analyze('更新至6集', correction)
        for text in ['', 'x'*20001, None]:
            with self.assertRaises(ValueError):
                progress.analyze(text)

    def test_traditional_chinese_and_total_first_metadata(self):
        result = progress.analyze('更新至第10集／全24集／連載中')
        self.assertEqual(result['recommendation'], 'watch')
        self.assertEqual((result['latest_episode'], result['total_episodes']), (10, 24))

    def test_negated_progress_is_not_available_episode_evidence(self):
        for text in ['共24集，尚未更新至24集', '并非全24集', '共24集，没有更新至第24集']:
            with self.subTest(text=text):
                self.assertEqual(progress.analyze(text)['recommendation'], 'review')
        result = progress.analyze('共24集，尚未更新至24集，当前更新至12集')
        self.assertEqual(result['latest_episode'], 12)
        self.assertEqual(result['recommendation'], 'watch')

    def test_explicit_missing_episodes_prevent_single_save_recommendation(self):
        for text in ['全24集（缺第8集）', '24集全，缺少第8集', '共24集 更新至24集，但资源不完整', '全集 缺集待补']:
            with self.subTest(text=text):
                self.assertEqual(progress.analyze(text)['recommendation'], 'watch')

    def test_negated_missing_episode_claims_do_not_schedule_indefinite_checks(self):
        for text in ['24集全，无缺集', '全24集，不缺集', '全24集，没有缺第8集', '24集全，并非不完整']:
            with self.subTest(text=text):
                self.assertEqual(progress.analyze(text)['recommendation'], 'once')
        self.assertEqual(progress.analyze('24集全，无缺集，但缺第8集')['recommendation'], 'watch')


if __name__ == '__main__':
    unittest.main()
