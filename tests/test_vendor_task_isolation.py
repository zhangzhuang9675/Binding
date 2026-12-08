import importlib
import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


VENDOR_ROOT = Path(__file__).resolve().parents[1] / "vendor" / "cloud-auto-save"


class VendorTaskIsolationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(VENDOR_ROOT))
        cls.module = importlib.import_module("quark_auto_save")

    @classmethod
    def tearDownClass(cls):
        sys.path.remove(str(VENDOR_ROOT))
        sys.modules.pop("quark_auto_save", None)

    def test_malformed_share_detail_is_classified_as_source_error(self):
        with self.assertRaises(self.module.ShareDetailError):
            self.module._detail_list({"code": 400, "message": "分享不存在"})

    def test_other_providers_keep_public_share_empty_token(self):
        response = {"status": 200, "data": {"stoken": ""}}
        self.assertEqual(self.module._task_share_token({}, response, "123pan"), "")

    def test_quark_token_and_detail_only_pause_for_explicit_revocation(self):
        with patch.object(self.module, "add_notify"), patch.object(sys, "stdout", new=io.StringIO()):
            for status, message, banned in ((429, "分享已取消", False), (400, "提取码错误", False),
                                            (401, "请先登录", False), (400, "分享已取消", True)):
                response = {"code": 1, "status": status, "message": message}
                task = {}
                self.assertIsNone(self.module._task_share_token(task, response, "quark"))
                self.assertEqual("shareurl_ban" in task, banned)
                with self.assertRaises(self.module.ShareDetailError) as error:
                    self.module._detail_list(response)
                self.assertEqual(error.exception.invalid, banned)

    def test_baidu_legacy_and_modern_share_pages_feed_the_transfer_listing(self):
        from adapters.baidu_adapter import BaiduAdapter
        meta = {"shareid": 7, "share_uk": 9, "uk": 64, "file_list": [
            {"fs_id": 42, "isdir": 1, "path": "/show", "server_filename": "show"}]}
        for html in ('<script type="application/json" id="locals-data">' + json.dumps(meta) + '</script>',
                     'locals.mset(' + json.dumps(meta, indent=2) + ');'):
            adapter = BaiduAdapter()
            adapter._session = Mock()
            adapter._request = Mock(return_value=Mock(text=html))
            adapter._api_list_shared_paths = Mock(return_value={"errno": 0, "list": [
                {"fs_id": 11, "isdir": 0, "path": "/show/E01.mkv"}]})
            share, pwd, folder, _ = adapter.extract_url("https://pan.baidu.com/s/1test#list/path=%2F")
            self.assertEqual((pwd, folder), ("", "/"))
            token = adapter.get_stoken(share, pwd)["data"]["stoken"]
            root = self.module._detail_list(adapter.get_detail(share, token, folder))
            self.assertEqual([row["fid"] for row in root], ["42"])
            files = self.module._detail_list(adapter.get_detail(share, token, root[0]["fid"]))
            self.assertEqual([row["file_name"] for row in files], ["E01.mkv"])
            adapter._api_list_shared_paths.assert_called_once_with("/show", 9, 7)
            self.assertEqual(adapter.extract_url("https://pan.baidu.com/s/1test#list/path=%2Fshow")[2], "/show")
            self.assertEqual(adapter.extract_url("https://pan.baidu.com/s/1test#abcd")[1], "abcd")

    def test_baidu_unrecognized_page_empty_root_and_provider_errors_do_not_become_deletion(self):
        from adapters.baidu_adapter import BaiduAdapter
        adapter = BaiduAdapter()
        adapter._session = Mock()
        adapter._request = Mock(return_value=Mock(text="<html>not a share listing</html>"))
        adapter._api_access_shared = Mock(return_value={"errno": -6})
        self.assertEqual(adapter.get_stoken("1test", "abcd")["status"], 500)
        task = {"taskname": "fixture", "shareurl": "https://pan.baidu.com/s/1test"}
        with patch.object(self.module, "add_notify") as notify, patch.object(sys, "stdout", new=io.StringIO()):
            with self.assertRaises(self.module.ShareDetailError) as failed:
                self.module._detail_list(adapter.get_detail("1test", "1test:", "/"))
            self.module._report_share_error(task, failed.exception)
            adapter._api_shared_paths = Mock(return_value={"shareid": 7, "share_uk": 9, "file_list": []})
            self.module.dir_check_and_save_with_adapter(adapter, task, "1test", "1test:", "/")
            self.assertNotIn("shareurl_ban", task)
            notify.assert_not_called()
            adapter._api_shared_paths.return_value = {"errno": 105}
            with self.assertRaises(self.module.ShareDetailError) as expired:
                self.module._detail_list(adapter.get_detail("1test", "1test:", "/"))
            self.module._report_share_error(task, expired.exception)
            self.assertEqual(task["shareurl_ban"], "分享链接已过期")

    def test_one_task_exception_does_not_stop_following_tasks(self):
        class Account:
            nickname = "fixture"

            def update_savepath_fid(self, tasks):
                return None

            def do_save_task(self, task):
                if task["taskname"] == "first":
                    raise RuntimeError("private fixture detail")
                return False

        tasks = [{"taskname": "first", "shareurl": "https://pan.quark.cn/s/a", "savepath": "/a"},
                 {"taskname": "second", "shareurl": "https://pan.quark.cn/s/b", "savepath": "/b"}]
        with patch.object(self.module.Config, "load_plugins", return_value=({}, {}, {})), \
             patch.object(self.module, "add_notify") as notify, \
             patch.object(sys, "stdout", new=io.StringIO()):
            self.module.CONFIG_DATA.clear()
            self.module.do_save(Account(), tasks)
        self.assertEqual(tasks[0].get("binding_last_error"), "task_execution_error")
        self.assertNotIn("binding_last_error", tasks[1])
        self.assertTrue(any("first" in call.args[0] for call in notify.call_args_list))


if __name__ == "__main__":
    unittest.main()
