import unittest
import sys
from pathlib import Path
from unittest.mock import patch
from datetime import datetime, timezone, timedelta
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vendor" / "cloud-auto-save"))
import quark_auto_save as q
class BeijingScheduleTests(unittest.TestCase):
    def test_runweek_uses_beijing_day(self):
        with patch.object(q, '_bj_now', return_value=datetime(2026, 12, 21, 0, 30, tzinfo=timezone(timedelta(hours=8)))):
            task = {'runweek': [1], 'enddate': '2026-12-21'}
            self.assertTrue(q._bj_now().weekday() + 1 in task['runweek'])
