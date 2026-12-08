"""Keep cron jobs aligned with wall time after a system sleep or clock adjustment."""
from apscheduler.schedulers.background import BackgroundScheduler


class WallClockScheduler(BackgroundScheduler):
    max_clock_wait = 30

    def _process_jobs(self):
        # APScheduler waits on a relative timer until the next wall-clock run.
        # A sleeping computer or a clock jump can leave that timer hours behind.
        wait = super()._process_jobs()
        return min(wait, self.max_clock_wait) if wait is not None else None
