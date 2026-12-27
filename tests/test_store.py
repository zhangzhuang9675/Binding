import tempfile
from datetime import datetime, timedelta, timezone
import unittest
from pathlib import Path

from film_share.models import Drive, Folder, TransferRequest, Work
from film_share.store import Store


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.temp.name) / "state.sqlite3")
        self.store = Store(self.path)
        self.work = Work("example:2026:s1", "示例剧", 2026, 1)
        self.store.upsert_work(self.work)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_import_is_repeatable_and_links_survive_reopen(self):
        folders = (
            Folder(Drive.BAIDU, "b-main", "1", "示-例-剧", "/资料/示-例-剧"),
            Folder(Drive.QUARK, "q-main", "1", "示例据", "/电视剧/示例据"),
        )
        for folder in folders:
            self.store.upsert_folder(folder)
            self.store.upsert_folder(folder)
            self.store.confirm_link(self.work.key, folder.drive, folder.account, folder.folder_id)
        self.store.close()
        self.store = Store(self.path)
        self.assertEqual(set(self.store.folders_for(self.work.key)), set(folders))
        self.assertEqual(len(self.store.all_folders()), 2)

    def test_reservation_is_atomic_across_connections(self):
        request = TransferRequest(self.work.key, Drive.QUARK, "q-main", "https://pan.quark.cn/s/example", "/影视/原名")
        other = Store(self.path)
        try:
            self.assertTrue(self.store.reserve_transfer(request))
            self.assertFalse(other.reserve_transfer(request))
            self.store.set_transfer_status(request, "unknown")
            self.assertEqual(other.transfer_status(request), "unknown")
            self.assertFalse(other.reserve_transfer(request))
        finally:
            other.close()

    def test_folder_identity_includes_account_and_drive(self):
        for account in ("q-one", "q-two"):
            self.store.upsert_folder(Folder(Drive.QUARK, account, "1", "示例剧", "/示例剧"))
        self.assertEqual(len(self.store.all_folders()), 2)

    def test_replacing_source_does_not_bypass_unknown_target_reservation(self):
        first = TransferRequest(self.work.key, Drive.QUARK, "q-main", "https://pan.quark.cn/s/first", "/影视/原名")
        replacement = TransferRequest(self.work.key, Drive.QUARK, "q-main", "https://pan.quark.cn/s/replacement", "/影视/原名")
        self.assertTrue(self.store.reserve_transfer(first))
        self.store.set_transfer_status(first, "unknown")
        self.assertFalse(self.store.reserve_transfer(replacement))
        self.assertEqual(self.store.transfer_status(replacement), "unknown")

    def test_confirmation_requires_existing_work_and_folder(self):
        with self.assertRaises(ValueError):
            self.store.confirm_link(self.work.key, Drive.QUARK, "missing", "missing")

    def test_unknown_transfer_status_is_rejected(self):
        request = TransferRequest(self.work.key, Drive.QUARK, "q-main", "https://pan.quark.cn/s/example", "/影视")
        self.store.reserve_transfer(request)
        with self.assertRaises(ValueError):
            self.store.set_transfer_status(request, "looks-successful")

    def test_stale_resource_reservation_recovers_to_unknown(self):
        request = TransferRequest(self.work.key, Drive.QUARK, "q-main", "https://pan.quark.cn/s/example", "/影视")
        self.store.reserve_resource_submission(request, 'fixture', 'once')
        old = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat(timespec='milliseconds').replace('+00:00', 'Z')
        with self.store.db:
            self.store.db.execute('UPDATE resource_submissions SET reserved_at=?', (old,))
        self.assertEqual(self.store.recover_reserved(60), 1)
        self.assertEqual(self.store.resource_submission(request, 'fixture')['status'], 'unknown')
        self.assertEqual(self.store.transfer_status(request), 'unknown')


if __name__ == "__main__":
    unittest.main()
