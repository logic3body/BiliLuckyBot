import contextlib
import io
import random
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

import scheduler
from bilibili_lottery.behavior.planner import BehaviorPlanner
from bilibili_lottery.behavior.repository import BehaviorRepository
from bilibili_lottery.behavior.settings import BehaviorSettings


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
        self.assertNotIn("random-interact", jobs)
        self.assertEqual(jobs["follow"].times, ((12, 0),))
        self.assertEqual(jobs["clean"].times, ((3, 0),))
        self.assertEqual(jobs["clean"].day_of_month, 1)
        self.assertEqual(
            jobs["clean"].args,
            ("clean", "--days", "90", "--limit", "50", "--confirm"),
        )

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
        self.assertEqual(mock_run.call_args.kwargs["timeout"], job.timeout)

    def test_execute_job_timeout_returns_124(self):
        job = scheduler.ScheduledJob("run", ("run",), ((8, 5),))
        with patch(
            "scheduler.subprocess.run",
            side_effect=scheduler.subprocess.TimeoutExpired("cmd", 1),
        ):
            code = scheduler.execute_job(job)
        self.assertEqual(code, 124)

    def test_execute_behavior_session_uses_run_session_command(self):
        completed = MagicMock(returncode=0)
        with patch("scheduler.subprocess.run", return_value=completed) as mock_run:
            code = scheduler.execute_behavior_session(12)
        self.assertEqual(code, 0)
        command = mock_run.call_args.args[0]
        self.assertEqual(
            command[2:],
            ["behavior", "run-session", "--session-id", "12"],
        )
        self.assertEqual(
            mock_run.call_args.kwargs["timeout"],
            scheduler.BEHAVIOR_SESSION_TIMEOUT,
        )

    def test_execute_behavior_session_timeout_returns_124(self):
        with patch(
            "scheduler.subprocess.run",
            side_effect=scheduler.subprocess.TimeoutExpired("cmd", 1),
        ):
            code = scheduler.execute_behavior_session(12)
        self.assertEqual(code, 124)

    def test_behavior_disabled_aliases(self):
        for alias in ("random-interact", "account-behavior"):
            self.assertIsNone(
                scheduler._load_behavior_runtime(
                    env={"BILI_DISABLE_JOBS": alias}
                )
            )


class SchedulerBehaviorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.repo = BehaviorRepository(Path(self.tmp.name) / "behavior.db")
        self.settings = BehaviorSettings()
        self.planner = BehaviorPlanner(
            self.repo, self.settings, rng=random.Random(1)
        )
        self.now = datetime(2026, 12, 19, 10, 0)
        self.plan_date = "2026-12-19"
        self.repo.create_plan(self.plan_date, {"view": 1}, self.now)

    def tearDown(self):
        try:
            self.repo.close()
        except Exception:
            pass
        self.tmp.cleanup()

    def _session(self, planned_start=None, status="planned"):
        start = planned_start or self.now
        return self.repo.create_session(
            self.plan_date,
            start,
            start + timedelta(minutes=10),
            600,
            1,
            self.now,
            status=status,
        )

    def test_due_session_marked_running_before_child_and_completed(self):
        session = self._session()
        observed = []

        def executor(session_id):
            observed.append(self.repo.get_session(session_id)["status"])
            return 0

        ran = scheduler._run_behavior_if_due(
            self.repo, self.now, executor=executor
        )
        self.assertTrue(ran)
        self.assertEqual(observed, ["running"])
        stored = self.repo.get_session(session["id"])
        self.assertEqual(stored["status"], "completed")
        self.assertEqual(stored["end_reason"], "completed")
        self.assertEqual(stored["started_at"], "2026-12-19T10:00:00")

    def test_scheduler_does_not_overwrite_child_missed_on_lock(self):
        session = self._session()

        def executor(session_id):
            self.repo.mark_session_missed(session_id, self.now, "run_lock")
            return 0

        self.assertTrue(
            scheduler._run_behavior_if_due(
                self.repo, self.now, executor=executor
            )
        )
        stored = self.repo.get_session(session["id"])
        self.assertEqual(stored["status"], "missed")
        self.assertEqual(stored["end_reason"], "run_lock")

    def test_overdue_session_is_missed_without_executor(self):
        session = self._session(self.now - timedelta(minutes=20))
        called = []
        ran = scheduler._run_behavior_if_due(
            self.repo,
            self.now,
            executor=lambda session_id: called.append(session_id) or 0,
        )
        self.assertFalse(ran)
        self.assertEqual(called, [])
        stored = self.repo.get_session(session["id"])
        self.assertEqual(stored["status"], "missed")
        self.assertEqual(stored["end_reason"], "overdue")

    def test_fixed_jobs_run_before_due_behavior_session(self):
        class StopLoop(Exception):
            pass

        session = self._session(self.now.replace(hour=9, minute=0))
        order = []
        calls = {"n": 0}

        def now_fn():
            calls["n"] += 1
            if calls["n"] == 1:
                return self.now.replace(hour=8, minute=59)
            return self.now.replace(hour=9, minute=0)

        def execute_behavior(session_id):
            order.append("behavior")
            raise StopLoop()

        runtime = (self.settings, self.repo, self.planner)
        job = scheduler.ScheduledJob("run", ("run",), ((9, 0),))
        with patch(
            "scheduler.execute_job",
            side_effect=lambda job: order.append("fixed") or 0,
        ):
            with self.assertRaises(StopLoop):
                scheduler.run_scheduler(
                    [job],
                    behavior_runtime=runtime,
                    now_fn=now_fn,
                    execute_behavior_fn=execute_behavior,
                )
        self.assertEqual(order, ["fixed", "behavior"])
        self.assertIsNotNone(session)

    def test_behavior_schedule_listing_shows_next_session(self):
        early = datetime(2026, 12, 19, 7, 0)
        runtime = (self.settings, self.repo, self.planner)
        with contextlib.redirect_stdout(io.StringIO()) as output:
            scheduler.print_behavior_schedule(now=early, runtime=runtime)
        text = output.getvalue()
        self.assertIn("account-behavior 开关: 已启用", text)
        self.assertIn("下一次会话:", text)
        self.assertIsNotNone(self.repo.get_plan("2026-12-19"))


if __name__ == "__main__":
    unittest.main()
