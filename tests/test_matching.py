import unittest

from film_share.matching import normalize_title, resolve
from film_share.models import Drive, Folder, Work


class MatchingTests(unittest.TestCase):
    def test_remove_separators_and_known_note(self):
        self.assertEqual(normalize_title("伟-大-的-长-征（先转存在看，避免数据丢失）"), "伟大的长征")

    def test_preserve_meaningful_numbers_and_unknown_subtitle(self):
        self.assertNotEqual(normalize_title("故事1988"), normalize_title("故事1998"))
        self.assertEqual(normalize_title("故事（第二季）"), "故事第二季")

    def test_matching_name_is_only_a_candidate_until_identity_confirmed(self):
        work = Work("one", "示例剧", 2026, 1)
        folders = (
            Folder(Drive.BAIDU, "b", "1", "示-例-剧", "/资料/示-例-剧"),
            Folder(Drive.QUARK, "q", "2", "示例据", "/剧集/示例据"),
        )
        result = resolve(work, folders, ())
        self.assertEqual(result.status, "review")
        self.assertEqual(set(result.folders), set(folders))
        confirmed = resolve(work, folders, (folders[0],))
        self.assertEqual(confirmed.status, "confirmed")
        self.assertEqual(confirmed.folders, (folders[0],))

    def test_unrelated_folders_are_absent(self):
        folder = Folder(Drive.QUARK, "q", "1", "办公备份", "/办公备份")
        self.assertEqual(resolve(Work("one", "示例剧", 2026, 1), (folder,), ()).status, "absent")

    def test_blank_title_cannot_be_declared_absent(self):
        with self.assertRaises(ValueError):
            resolve(Work("one", " -- ", 2026, 1), (), ())


if __name__ == "__main__":
    unittest.main()
