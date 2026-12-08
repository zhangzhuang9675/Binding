import importlib.util
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from apscheduler.events import EVENT_JOB_MISSED

from integrations.cas_admin_bridge import _scheduler_state


module = Path(__file__).resolve().parents[1] / 'vendor/cloud-auto-save/utils/scheduling.py'
spec = importlib.util.spec_from_file_location('binding_test_scheduling', module)
scheduling = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scheduling)


class SchedulerResumeTests(unittest.TestCase):
    def test_clock_jump_runs_due_job_once_and_skips_expired_job(self):
        base = datetime.now(timezone.utc)
        waiting, executed, missed = (threading.Event() for _ in range(3))
        called = []

        class Clock(datetime):
            current = base

            @classmethod
            def now(cls, tz=None):
                return cls.current.astimezone(tz)

        class Scheduler(scheduling.WallClockScheduler):
            max_clock_wait = 0.05

            def _process_jobs(self):
                delay = super()._process_jobs()
                waiting.set()
                return delay

        def job(name):
            called.append(name)
            executed.set()

        with patch('apscheduler.schedulers.base.datetime', Clock), patch('apscheduler.executors.base.datetime', Clock):
            scheduler = Scheduler(timezone=timezone.utc)
            scheduler.add_listener(lambda event: missed.set(), EVENT_JOB_MISSED)
            for name, hours in [('old', 1), ('due', 4)]:
                scheduler.add_job(job, 'date', run_date=base + timedelta(hours=hours), args=[name],
                                  misfire_grace_time=300)
            scheduler.start()
            try:
                self.assertTrue(waiting.wait(3))
                Clock.current = base + timedelta(hours=4, seconds=5)
                self.assertTrue(executed.wait(3))
                self.assertTrue(missed.wait(3))
            finally:
                scheduler.shutdown()
        self.assertEqual(called, ['due'])

    def test_diagnostics_distinguish_overdue_idle_scheduler_from_a_paused_one(self):
        job = SimpleNamespace(id='test', next_run_time=datetime.now(timezone.utc) - timedelta(minutes=10))
        scheduler = SimpleNamespace(state=1, get_jobs=lambda: [job])
        self.assertEqual(_scheduler_state({'scheduler': scheduler})['status'], 'stale')
        scheduler.state = 2
        self.assertEqual(_scheduler_state({'scheduler': scheduler})['status'], 'paused')
