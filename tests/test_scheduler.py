import unittest
from datetime import datetime
from unittest.mock import MagicMock, patch

import scheduler


class NextRunTests(unittest.TestCase):
    def test_daily_later_today(self):
        job = scheduler.ScheduledJob("run", ("run",), ((8, 5),))
        now = datetime(2026, 12, 19, 7, 0)
        self.assertEqual(scheduler.next_run_for(job, now), datetime(2026, 12, 19, 8, 5))

    def test_daily_already_passed_moves_to_tomorrow(self):
        job = scheduler.ScheduledJob("run", ("run",), ((8, 5),))
        now = datetime(2026, 12, 19, 8, 5)
        self.assertEqual(scheduler.next_run_for(job, now), datetime(2026, 12, 20, 8, 5))

    def test_daily_multiple_times_picks_earliest(self):
        job = scheduler.ScheduledJob("check", ("check-lottery",), ((9, 0), (21, 0)))
        self.assertEqual(
            scheduler.next_run_for(job, datetime(2026, 12, 19, 8, 59)),
            datetime(2026, 12, 19, 9, 0),
        )
        self.assertEqual(
            scheduler.next_run_for(job, datetime(2026, 12, 19, 9, 1)),
            datetime(2026, 12, 19, 21, 0),
        )
        self.assertEqual(
            scheduler.next_run_for(job, datetime(2026, 12, 19, 21, 1)),
            datetime(2026, 12, 20, 9, 0),
        )

    def test_monthly_before_day(self):
        job = scheduler.ScheduledJob("clean", ("clean",), ((3, 30),), day_of_month=1)
        self.assertEqual(
            scheduler.next_run_for(job, datetime(2026, 12, 19, 10, 0)),
            datetime(2027, 1, 1, 3, 30),
        )

    def test_monthly_same_day_before_and_after(self):
        job = scheduler.ScheduledJob("clean", ("clean",), ((3, 30),), day_of_month=19)
        self.assertEqual(
            scheduler.next_run_for(job, datetime(2026, 12, 19, 3, 0)),
            datetime(2026, 12, 19, 3, 30),
        )
        self.assertEqual(
            scheduler.next_run_for(job, datetime(2026, 12, 19, 4, 0)),
            datetime(2027, 1, 19, 3, 30),
        )

    def test_monthly_day_clamped_to_month_end(self):
        job = scheduler.ScheduledJob("clean", ("clean",), ((3, 30),), day_of_month=31)
        self.assertEqual(
            scheduler.next_run_for(job, datetime(2026, 2, 1, 0, 0)),
            datetime(2026, 2, 28, 3, 30),
        )

    def test_build_jobs_can_disable(self):
        jobs = scheduler.build_jobs({"BILI_DISABLE_JOBS": "random-interact, follow"})
        names = [job.name for job in jobs]
        self.assertNotIn("random-interact", names)
        self.assertNotIn("follow", names)
        self.assertIn("run", names)
        self.assertIn("check-lottery", names)

    def test_default_jobs_match_legacy_qinglong_schedule(self):
        jobs = {job.name: job for job in scheduler.DEFAULT_JOBS}
        self.assertEqual(jobs["run"].times, ((10, 0),))
        self.assertEqual(jobs["check-cookie"].times, ((14, 50),))
        self.assertEqual(jobs["check-lottery"].times, ((9, 0), (21, 0)))
        self.assertEqual(jobs["random-interact"].args, ("random", "3"))
        self.assertEqual(jobs["random-interact"].times, ((9, 0), (14, 0), (20, 0)))
        self.assertEqual(jobs["follow"].times, ((12, 0),))
        self.assertEqual(jobs["clean"].times, ((3, 0),))
        self.assertEqual(jobs["clean"].day_of_month, 1)

    def test_default_jobs_unique_names(self):
        names = [job.name for job in scheduler.DEFAULT_JOBS]
        self.assertEqual(len(names), len(set(names)))

    def test_execute_job_uses_fetch_script(self):
        job = scheduler.ScheduledJob("run", ("run",), ((8, 5),))
        completed = MagicMock(returncode=0)
        with patch("scheduler.subprocess.run", return_value=completed) as mock_run:
            code = scheduler.execute_job(job)
        self.assertEqual(code, 0)
        command = mock_run.call_args.args[0]
        self.assertEqual(command[0], scheduler.sys.executable)
        self.assertEqual(command[1], str(scheduler.FETCH_SCRIPT))
        self.assertEqual(command[2:], ["run"])
        self.assertEqual(mock_run.call_args.kwargs["cwd"], scheduler.PROJECT_ROOT)


if __name__ == "__main__":
    unittest.main()
