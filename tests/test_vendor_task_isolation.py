import importlib
import io
import sys
import unittest
from pathlib import Path
from unittest.mock import patch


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
