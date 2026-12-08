"""Cross-disk registration notices with complete and split releases."""
import unittest

from tests import test_registration_notifications as fixtures


class MixedEditionNotifications(unittest.TestCase):
    setUp = fixtures.RegistrationNotificationTests.setUp
    new = fixtures.RegistrationNotificationTests.new
    configure = fixtures.RegistrationNotificationTests.configure
    fresh_inventory = fixtures.RegistrationNotificationTests.fresh_inventory
    inventory = fixtures.RegistrationNotificationTests.inventory
    verify = fixtures.RegistrationNotificationTests.verify

    def test_source_notices_use_number_and_part_or_explicit_whole_file(self):
        observations = self.observed[self.row['id']]
        for row in observations.values():
            row['instalments'] = []
        self.configure()
        issue = fixtures.issue
        observations['baidu']['instalments'] = [issue('')]
        observations['quark']['instalments'] = [issue('上'),issue('下')]
        self.assertEqual(self.notices.process()['queued'], 0)
        observations['baidu']['full'] = [issue('')]
        self.assertEqual(self.notices.process()['queued'], 1)
        self.assertEqual(self.proofs[-1], [issue('上'),issue('下')])
        self.assertEqual(self.notices.process()['queued'], 0)

    def test_full_file_already_on_both_drives_suppresses_split_baseline_repeats(self):
        observations = self.observed[self.row['id']]
        issue = fixtures.issue
        for row in observations.values():
            row.update(instalments=[issue('')], full=[issue('')])
        self.configure()
        observations['quark'].update(instalments=[issue('上'),issue('下')], full=[])
        self.assertEqual(self.notices.process()['queued'], 0)
