import tempfile
import unittest

from film_share.destination_snapshots import DestinationSnapshotStore


class DestinationSnapshotStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = DestinationSnapshotStore(self.temp.name + '/web.sqlite3')
        self.common = dict(service='svc', work_key='work-1', followup_id=2, drive='quark',
                           account='account-a', account_fingerprint='fp-a', normalized_path='/影视/作品')

    @staticmethod
    def entries(*episodes):
        return [{'fid': f'f{episode}', 'name': f'S01E{episode:02d}.mp4',
                 'path': f'S01E{episode:02d}.mp4', 'size': episode * 10,
                 'episode': episode, 'season': 1} for episode in episodes]

    def test_first_complete_snapshot_is_baseline_and_delta_is_incremental(self):
        first = self.store.capture(**self.common, entries=self.entries(1, 2), complete=True,
                                   episode_numbers=[1, 2], latest_season=1, latest_episode=2)
        second = self.store.capture(**self.common, entries=self.entries(1, 2, 3), complete=True,
                                    episode_numbers=[1, 2, 3], latest_season=1, latest_episode=3)
        self.assertEqual(self.store.compare(None, first)['episodes'], [])
        self.assertEqual(self.store.compare(first, second)['episodes'], [3])
        self.assertEqual(self.store.latest('work-1', 'quark', 'account-a', service='svc')['latest_episode'], 3)

    def test_incomplete_snapshot_does_not_replace_complete_snapshot(self):
        complete = self.store.capture(**self.common, entries=self.entries(1, 2), complete=True,
                                      episode_numbers=[1, 2])
        partial = self.store.capture(**self.common, entries=self.entries(1, 2, 3), complete=False,
                                     episode_numbers=[1, 2, 3], reason='分页未完成')
        latest = self.store.latest('work-1', 'quark', 'account-a', service='svc')
        self.assertEqual(latest['id'], complete['id'])
        self.assertFalse(self.store.compare(complete, partial)['complete'])

    def test_same_content_is_deduplicated_and_account_isolation_is_preserved(self):
        first = self.store.capture(**self.common, entries=self.entries(1), complete=True)
        duplicate = self.store.capture(**self.common, entries=self.entries(1), complete=True)
        self.assertEqual(first['id'], duplicate['id'])
        other = self.store.capture(**{**self.common, 'account_fingerprint': 'fp-b'},
                                   entries=self.entries(1), complete=True)
        self.assertNotEqual(first['id'], other['id'])
        self.assertNotIn('account_fingerprint', other)

    def test_large_snapshot_reports_visible_count_and_truncation(self):
        entries = [{'fid': f'f{index}', 'name': f'{index}.mp4', 'path': f'{index}.mp4', 'size': 1}
                   for index in range(501)]
        snapshot = self.store.capture(**self.common, entries=entries, complete=True)
        self.assertEqual(snapshot['entry_count'], 501)
        self.assertEqual(snapshot['visible_entry_count'], 500)
        self.assertTrue(snapshot['entries_truncated'])


if __name__ == '__main__':
    unittest.main()
