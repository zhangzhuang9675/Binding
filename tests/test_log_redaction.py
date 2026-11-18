import importlib.util
import logging
from pathlib import Path
import unittest


LOGGER_PATH = Path(__file__).parents[1] / "vendor" / "cloud-auto-save" / "utils" / "logger.py"
SPEC = importlib.util.spec_from_file_location("binding_vendor_logger", LOGGER_PATH)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(MODULE)


class LogRedactionTests(unittest.TestCase):
    def test_share_passcode_and_fragment_are_removed(self):
        value = "share=https://pan.baidu.com/s/abc?pwd=1234&foo=bar#list/path"
        redacted = MODULE.redact_sensitive_text(value)
        self.assertEqual(redacted, "share=https://pan.baidu.com/s/abc?foo=bar")
        self.assertNotIn("1234", redacted)
        self.assertNotIn("#list", redacted)

    def test_non_share_urls_keep_their_query(self):
        value = "callback=https://example.test/path?pwd=1234"
        self.assertEqual(MODULE.redact_sensitive_text(value), "callback=https://example.test/path?pwd=[redacted]")

    def test_logging_filter_redacts_message_and_arguments(self):
        record = logging.LogRecord("test", logging.INFO, __file__, 1, "url=%s", (), None)
        record.args = ("https://pan.quark.cn/s/abc?pwd=5678",)
        self.assertTrue(MODULE.SensitiveDataFilter().filter(record))
        self.assertEqual(record.args, ("https://pan.quark.cn/s/abc",))


if __name__ == "__main__":
    unittest.main()
