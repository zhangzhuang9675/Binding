import unittest

from film_share.messaging import GroupChannel, GroupMessage, GroupTarget, build_group_message, validate_targets


class MessagingTests(unittest.TestCase):
    def test_only_qq_and_xiaohongshu_group_targets_are_allowed(self):
        targets = (GroupTarget(GroupChannel.QQ, "same"), GroupTarget(GroupChannel.XIAOHONGSHU))
        self.assertEqual(validate_targets(targets), targets)
        for target in (GroupTarget("note", "group-1"), GroupTarget(GroupChannel.QQ, " ")):
            with self.subTest(target=target), self.assertRaises(ValueError):
                validate_targets((target,))

    def test_empty_or_duplicate_target_is_rejected(self):
        with self.assertRaises(ValueError):
            validate_targets(())
        duplicate = (GroupTarget(GroupChannel.QQ, "same"), GroupTarget(GroupChannel.QQ, "same"))
        with self.assertRaises(ValueError):
            validate_targets(duplicate)

    def test_xiaohongshu_identifier_is_optional_but_qq_identifier_is_required(self):
        target = GroupTarget(GroupChannel.XIAOHONGSHU)
        self.assertEqual(validate_targets((target,))[0].identifier, "")
        with self.assertRaises(ValueError):
            validate_targets((GroupTarget(GroupChannel.QQ),))

    def test_name_only_xiaohongshu_targets_are_deduplicated_by_name(self):
        targets = (
            GroupTarget(GroupChannel.XIAOHONGSHU, name="群一"),
            GroupTarget(GroupChannel.XIAOHONGSHU, name="群二"),
        )
        self.assertEqual(validate_targets(targets), targets)
        with self.assertRaises(ValueError):
            validate_targets((
                GroupTarget(GroupChannel.XIAOHONGSHU, name="群一"),
                GroupTarget(GroupChannel.XIAOHONGSHU, name="群一"),
            ))

    def test_message_contains_body_both_links_and_optional_poster(self):
        links = ("https://pan.baidu.com/s/example", "https://pan.quark.cn/s/example")
        message = build_group_message(" 示例剧 ", " 更新到第 6 集 ", links, "C:/posters/example.jpg")
        self.assertIsInstance(message, GroupMessage)
        self.assertEqual(message.text, "示例剧\n\n更新到第 6 集\n\n" + "\n".join(links))
        self.assertEqual(message.share_urls, links)
        self.assertEqual(message.poster_path, "C:/posters/example.jpg")
        self.assertIsNone(build_group_message("示例剧", "已完结", links).poster_path)

    def test_message_requires_title_body_and_one_share_url(self):
        for args in (("", "正文", ("https://pan.baidu.com/s/example",), None), ("标题", "", ("https://pan.baidu.com/s/example",), None), ("标题", "正文", (), None)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                build_group_message(*args)


if __name__ == "__main__":
    unittest.main()
