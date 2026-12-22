import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import scheduler
from bilibili_lottery.job_status import (
    latest_job_runs,
    load_job_runs,
    notify_job_failure,
    record_job_run,
)


class JobStatusTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.path = Path(self.tmpdir.name) / "job_runs.json"

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_record_and_load_newest_first(self):
        start = datetime(2026, 12, 21, 10, 0, 0)
        record_job_run(
            "run", 0, start, start + timedelta(seconds=12), ("run",), path=self.path
        )
        record_job_run(
            "check-lottery",
            1,
            start + timedelta(minutes=1),
            start + timedelta(minutes=1, seconds=3),
            ("check-lottery",),
            path=self.path,
        )

        runs = load_job_runs(path=self.path)
        self.assertEqual([run["job"] for run in runs], ["check-lottery", "run"])
        self.assertEqual(runs[0]["status"], "failed")
        self.assertEqual(runs[0]["exit_code"], 1)
        self.assertEqual(runs[0]["duration_seconds"], 3.0)
        self.assertEqual(runs[1]["status"], "success")
        self.assertEqual(runs[1]["args"], ["run"])

    def test_record_keeps_max_entries(self):
        start = datetime(2026, 12, 21, 10, 0, 0)
        for index in range(5):
            record_job_run(
                f"job-{index}",
                0,
                start,
                start,
                (),
                path=self.path,
                max_entries=3,
            )
        runs = load_job_runs(path=self.path)
        self.assertEqual(len(runs), 3)
        self.assertEqual(runs[0]["job"], "job-4")

    def test_corrupt_file_returns_empty(self):
        self.path.write_text("not-json", encoding="utf-8")
        self.assertEqual(load_job_runs(path=self.path), [])

    def test_latest_job_runs_picks_first_per_name(self):
        runs = [
            {"job": "run", "status": "failed"},
            {"job": "check-cookie", "status": "success"},
            {"job": "run", "status": "success"},
        ]
        latest = latest_job_runs(runs)
        self.assertEqual(latest["run"]["status"], "failed")
        self.assertEqual(latest["check-cookie"]["status"], "success")

    def test_notify_job_failure_skips_without_sckey(self):
        config = type("Config", (), {"SERVERCHAN_SCKEY": ""})()
        with (
            patch("bilibili_lottery.config_loader.load_config", return_value=config),
            patch("bilibili_lottery.job_status.serverchan_push") as mock_push,
        ):
            self.assertFalse(notify_job_failure("run", 1, 2.5))
        mock_push.assert_not_called()

    def test_notify_job_failure_pushes_when_configured(self):
        config = type("Config", (), {"SERVERCHAN_SCKEY": "SCT-test"})()
        with (
            patch("bilibili_lottery.config_loader.load_config", return_value=config),
            patch(
                "bilibili_lottery.job_status.serverchan_push", return_value=True
            ) as mock_push,
        ):
            self.assertTrue(notify_job_failure("run", 1, 2.5))
        mock_push.assert_called_once()
        self.assertIn("run", mock_push.call_args.args[1])

    def test_scheduler_records_run_and_notifies_failure(self):
        class StopLoop(Exception):
            pass

        start = datetime(2026, 12, 21, 9, 59, 0)
        due = datetime(2026, 12, 21, 10, 0, 0)
        job = scheduler.ScheduledJob("run", ("run",), ((10, 0),))
        calls = {"n": 0}

        def now_fn():
            calls["n"] += 1
            if calls["n"] == 1:
                return start
            if calls["n"] >= 5:
                raise StopLoop()
            return due

        recorded = []
        notified = []

        def record(*args):
            recorded.append(args)

        def notify(*args):
            notified.append(args)

        with patch("scheduler.execute_job", return_value=1):
            with self.assertRaises(StopLoop):
                scheduler.run_scheduler(
                    [job],
                    behavior_runtime=None,
                    now_fn=now_fn,
                    record_job_run_fn=record,
                    notify_job_failure_fn=notify,
                )

        self.assertEqual(len(recorded), 1)
        self.assertEqual(recorded[0][0], "run")
        self.assertEqual(recorded[0][1], 1)
        self.assertEqual(recorded[0][4], ("run",))
        self.assertEqual(notified, [("run", 1, 0.0)])


if __name__ == "__main__":
    unittest.main()
