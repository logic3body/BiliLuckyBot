import contextlib
import io
import random
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import fetch
from bilibili_lottery.behavior.context import SessionApi
from bilibili_lottery.behavior.engine import BehaviorEngine
from bilibili_lottery.behavior.planner import BehaviorPlanner
from bilibili_lottery.behavior.repository import BehaviorRepository
from bilibili_lottery.behavior.service import (
    behavior_plan,
    behavior_preview,
    behavior_status,
)
from bilibili_lottery.behavior.settings import BehaviorSettings
from bilibili_lottery.behavior.timeutil import date_str
from bilibili_lottery.locking import run_lock
from tests.behavior_helpers import (
    FakeClient,
    FakeClock,
    FixedRng,
    make_homepage_item,
    make_profile,
    make_video,
)

NOW = datetime(2026, 12, 19, 10, 0)


class WatchRng:
    def choices(self, seq, weights=None, k=1):
        if seq and isinstance(seq[0], str) and "fast" in seq:
            return ["near"] * k
        return [seq[0]] * k

    def uniform(self, start, end):
        return start

    def randint(self, start, end):
        return start

    def random(self):
        return 0.0


class EngineTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "behavior.db"
        self.repo = BehaviorRepository(self.db_path)
        self.now = NOW
        self.plan_date = date_str(self.now)
        self.clock = FakeClock(self.now)
        self.client = FakeClient()

    def tearDown(self):
        self.repo.close()
        self.tmp.cleanup()

    def _engine(
        self,
        settings=None,
        rng=None,
        recover=None,
        client=None,
        clock=None,
    ):
        settings = settings or BehaviorSettings()
        planner = BehaviorPlanner(self.repo, settings, rng=random.Random(1))
        return BehaviorEngine(
            self.repo,
            settings,
            planner,
            client or self.client,
            rng=rng or random.Random(4),
            clock=clock or self.clock,
            sleep=(clock or self.clock).sleep,
            monotonic=(clock or self.clock).monotonic,
            recover_credential=recover,
        )

    def _create_session(
        self,
        targets,
        max_items,
        duration=1200,
        status="planned",
        profile=True,
        planned_start=None,
    ):
        plan = self.repo.get_plan(self.plan_date)
        if plan is None:
            self.repo.create_plan(self.plan_date, targets, self.now)
        if profile:
            self.repo.save_profile(
                self.plan_date, make_profile(), self.now
            )
        start = planned_start or self.now
        return self.repo.create_session(
            self.plan_date,
            start,
            start + timedelta(seconds=duration),
            duration,
            max_items,
            self.now,
            status=status,
        )

    def _homepage_for(self, count, duration=120):
        items = []
        for index in range(count):
            bvid = f"BV7{index:09d}"
            items.append(make_homepage_item(bvid, title=f"编程视频{index}"))
            self.client.video_infos[bvid] = make_video(
                bvid,
                title=f"编程视频{index}",
                duration=duration,
                author_uid=str(100 + index),
            )
        self.client.homepage = {"item": items}
        return items

    async def test_browse_reports_watch_once_and_consumes_content(self):
        settings = BehaviorSettings(actions=set(), watch_history=True)
        self._homepage_for(3)
        session = self._create_session(
            {"view": 3, "like": 0, "coin": 0, "favorite": 0,
             "comment": 0, "repost": 0, "follow": 0},
            max_items=3,
            duration=1200,
        )
        engine = self._engine(settings=settings, rng=random.Random(5))
        result = await engine.run_session(session["id"])
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["reason"], "completed")
        self.assertEqual(result["viewed"], 3)
        items = self.repo.get_session_items(session["id"])
        self.assertEqual(len(items), 3)
        self.assertEqual(
            {item["item_type"] for item in items}, {"video"}
        )
        self.assertEqual(
            {item["report_status"] for item in items}, {"success"}
        )
        for item in items:
            self.assertGreater(item["reported_progress"], 0)
            self.assertIn(item["watch_mode"], ("fast", "partial", "near"))
        reports = [
            call for call in self.client.write_calls
            if call[0] == "report_watch_history"
        ]
        self.assertEqual(len(reports), 3)
        reported_bvids = [call[1][0] for call in reports]
        self.assertEqual(len(set(reported_bvids)), 3)
        self.assertFalse(hasattr(self.client, "report_start_watching"))
        for bvid in reported_bvids:
            content = self.repo.get_content("video", bvid)
            self.assertEqual(content["status"], "consumed")
            self.assertIsNotNone(content["consumed_at"])
        self.assertEqual(self.repo.count_daily_viewed(self.plan_date), 3)
        stored = self.repo.get_session(session["id"])
        self.assertEqual(stored["status"], "completed")
        self.assertLessEqual(stored["api_calls"], 60)

    async def test_watch_time_is_clipped_by_session_remaining_time(self):
        settings = BehaviorSettings(actions=set(), watch_history=True)
        self._homepage_for(2, duration=1000)
        session = self._create_session(
            {"view": 5, "like": 0, "coin": 0, "favorite": 0,
             "comment": 0, "repost": 0, "follow": 0},
            max_items=5,
            duration=12,
        )
        engine = self._engine(settings=settings, rng=WatchRng())
        result = await engine.run_session(session["id"])
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["reason"], "time_limit")
        reports = [
            call for call in self.client.write_calls
            if call[0] == "report_watch_history"
        ]
        self.assertEqual(len(reports), 1)
        progress = reports[0][1][1]
        self.assertLessEqual(progress, 12)
        self.assertGreater(progress, 0)
        stored = self.repo.get_session(session["id"])
        started = datetime.fromisoformat(stored["started_at"])
        ended = datetime.fromisoformat(stored["ended_at"])
        self.assertLessEqual((ended - started).total_seconds(), 12)

    async def test_dry_run_makes_no_write_requests(self):
        settings = BehaviorSettings(dry_run=True)
        self._homepage_for(1)
        session = self._create_session(
            {"view": 1, "like": 5, "coin": 1, "favorite": 1,
             "comment": 1, "repost": 1, "follow": 1},
            max_items=1,
        )
        engine = self._engine(settings=settings)
        result = await engine.run_session(session["id"])
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["reason"], "dry_run")
        self.assertEqual(self.client.write_attempts, [])
        self.assertEqual(self.client.write_calls, [])
        self.assertEqual(self.repo.get_recent_actions(), [])
        self.assertEqual(self.repo.get_session_items(session["id"]), [])
        self.assertEqual(self.repo.count_available(), 1)
        self.assertEqual(
            self.repo.get_content("video", "BV7000000000")["status"],
            "available",
        )

    async def test_auth_breaker_blocks_until_recovery_succeeds(self):
        session = self._create_session(
            {"view": 1, "like": 0, "coin": 0, "favorite": 0,
             "comment": 0, "repost": 0, "follow": 0},
            max_items=1,
            profile=False,
        )
        self.repo.add_breaker("auth", "cookie expired", active_at=self.now)
        calls = []

        async def recover_fail():
            calls.append("recover")
            return False

        engine = self._engine(
            settings=BehaviorSettings(actions=set()), recover=recover_fail
        )
        result = await engine.run_session(session["id"])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason"], "auth")
        self.assertEqual(calls, ["recover"])
        self.assertEqual(self.client.read_calls, [])
        self.assertEqual(self.client.write_attempts, [])
        self.assertTrue(self.repo.has_active_auth_breaker(self.now))

        # 恢复成功时清除认证熔断并继续执行
        settings = BehaviorSettings(actions=set(), watch_history=False)
        self._homepage_for(1)
        session2 = self.repo.create_session(
            date_str(self.now + timedelta(days=1)),
            self.now + timedelta(days=1),
            self.now + timedelta(days=1) + timedelta(minutes=10),
            600,
            1,
            self.now + timedelta(days=1),
        )
        self.repo.create_plan(
            date_str(self.now + timedelta(days=1)),
            {"view": 1, "like": 0, "coin": 0, "favorite": 0,
             "comment": 0, "repost": 0, "follow": 0},
            self.now + timedelta(days=1),
        )
        self.repo.save_profile(
            date_str(self.now + timedelta(days=1)),
            make_profile(),
            self.now + timedelta(days=1),
        )
        next_clock = FakeClock(self.now + timedelta(days=1))
        recovered = []

        async def recover_ok():
            recovered.append("ok")
            return True

        client = FakeClient()
        client.homepage = self.client.homepage
        client.video_infos = self.client.video_infos
        engine2 = self._engine(
            settings=settings,
            rng=random.Random(2),
            recover=recover_ok,
            client=client,
            clock=next_clock,
        )
        result2 = await engine2.run_session(session2["id"])
        self.assertEqual(result2["status"], "completed")
        self.assertEqual(recovered, ["ok"])
        self.assertFalse(
            self.repo.has_active_auth_breaker(self.now + timedelta(days=1))
        )

    async def test_auth_breaker_not_recovered_on_later_session_same_day(self):
        self.repo.create_plan(
            self.plan_date,
            {"view": 1, "like": 0, "coin": 0, "favorite": 0,
             "comment": 0, "repost": 0, "follow": 0},
            self.now,
        )
        first = self.repo.create_session(
            self.plan_date,
            self.now - timedelta(hours=1),
            self.now - timedelta(minutes=50),
            600,
            1,
            self.now - timedelta(hours=1),
            status="completed",
        )
        second = self.repo.create_session(
            self.plan_date,
            self.now,
            self.now + timedelta(minutes=10),
            600,
            1,
            self.now,
        )
        self.repo.add_breaker("auth", "cookie expired", active_at=self.now)
        calls = []

        async def recover():
            calls.append("recover")
            return True

        engine = self._engine(
            settings=BehaviorSettings(actions=set()), recover=recover
        )
        result = await engine.run_session(second["id"])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason"], "auth")
        self.assertEqual(calls, [])
        self.assertIsNotNone(first)

    async def test_three_general_failures_trip_six_hour_breaker(self):
        self._create_session(
            {"view": 3, "like": 0, "coin": 0, "favorite": 0,
             "comment": 0, "repost": 0, "follow": 0},
            max_items=3,
        )
        for name in (
            "get_homepage_videos",
            "get_follow_feed_page",
            "get_hot_dynamics",
        ):
            self.client.read_errors[name] = RuntimeError("network down")
        settings = BehaviorSettings()
        session = self.repo.list_sessions(self.plan_date)[0]
        engine = self._engine(settings=settings)
        result = await engine.run_session(session["id"])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason"], "general_failures")
        names = [call[0] for call in self.client.read_calls]
        self.assertEqual(
            names,
            ["get_homepage_videos", "get_follow_feed_page", "get_hot_dynamics"],
        )
        breakers = self.repo.active_breakers(self.now)
        self.assertEqual(len(breakers), 1)
        self.assertEqual(breakers[0]["breaker_type"], "general_failures")
        self.assertGreaterEqual(breakers[0]["resume_at"], "2026-12-19T16:00:00")
        self.assertLessEqual(breakers[0]["resume_at"], "2026-12-19T16:00:05")

    async def test_daily_api_limit_ends_session_early(self):
        session = self._create_session(
            {"view": 1, "like": 0, "coin": 0, "favorite": 0,
             "comment": 0, "repost": 0, "follow": 0},
            max_items=1,
        )
        for _ in range(120):
            self.assertTrue(self.repo.consume_api_call(self.plan_date, 120))
        engine = self._engine(settings=BehaviorSettings(actions=set()))
        result = await engine.run_session(session["id"])
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["reason"], "api_limit")
        self.assertEqual(self.client.read_calls, [])
        self.assertEqual(self.client.write_attempts, [])


class ServicePreviewTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "behavior.db"
        self.patcher = patch(
            "bilibili_lottery.paths.BEHAVIOR_DB_FILE", self.db_path
        )
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.tmp.cleanup()

    def test_plan_and_status_are_local_only(self):
        settings = BehaviorSettings()
        with patch(
            "bilibili_lottery.behavior.service.local_now", return_value=NOW
        ):
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(
                    behavior_plan(settings, "2026-12-20"), 0
                )
            self.assertIn("日期: 2026-12-20", output.getvalue())
            repo = BehaviorRepository()
            try:
                plan = repo.get_plan("2026-12-20")
                sessions = repo.list_sessions("2026-12-20")
            finally:
                repo.close()
            self.assertIsNotNone(plan)
            self.assertIn(len(sessions), (2, 3, 4))
            self.assertEqual(behavior_plan(settings, date_str(NOW)), 0)
            with contextlib.redirect_stdout(io.StringIO()) as status_output:
                self.assertEqual(behavior_status(settings), 0)
            self.assertIn("剩余配额", status_output.getvalue())
            self.assertIn("熔断状态", status_output.getvalue())
        with patch(
            "bilibili_lottery.behavior.service.local_now", return_value=NOW
        ):
            self.assertEqual(behavior_plan(settings, "2026-12-20"), 0)

    async def test_preview_reads_content_but_writes_nothing(self):
        settings = BehaviorSettings(interest_keywords=["编程"])
        client = FakeClient()
        client.homepage = {
            "item": [make_homepage_item("BV8000000001", title="编程入门")]
        }
        client.video_infos["BV8000000001"] = make_video(
            "BV8000000001", title="编程入门"
        )
        credential = SimpleNamespace(dedeuserid="999")
        with (
            patch(
                "bilibili_lottery.behavior.service.local_now",
                return_value=NOW,
            ),
            patch(
                "bilibili_lottery.behavior.service.ensure_credential",
                new=AsyncMock(return_value=credential),
            ),
            patch(
                "bilibili_lottery.behavior.service.BiliClient",
                return_value=client,
            ),
            patch(
                "bilibili_lottery.behavior.context.SessionApi._sleep",
                new=AsyncMock(),
            ),
        ):
            with contextlib.redirect_stdout(io.StringIO()) as output:
                code = await behavior_preview(settings)
        self.assertEqual(code, 0)
        self.assertIn("候选内容", output.getvalue())
        self.assertEqual(client.write_attempts, [])
        self.assertEqual(client.write_calls, [])
        repo = BehaviorRepository()
        try:
            self.assertEqual(repo.get_recent_actions(), [])
            plan = repo.get_plan(date_str(NOW))
            self.assertIsNotNone(plan)
            self.assertTrue(
                all(
                    session["status"] == "planned"
                    for session in repo.list_sessions(date_str(NOW))
                )
            )
            self.assertIsNotNone(repo.get_profile_for_date(date_str(NOW)))
        finally:
            repo.close()


class FetchBehaviorCliTests(unittest.TestCase):
    def test_run_session_lock_conflict_marks_missed(self):
        with TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "behavior.db"
            lock_path = Path(tmp) / "run.lock"
            with patch(
                "bilibili_lottery.paths.BEHAVIOR_DB_FILE", db_path
            ):
                repo = BehaviorRepository(db_path)
                repo.create_plan("2026-12-19", {"view": 1}, NOW)
                session = repo.create_session(
                    "2026-12-19",
                    NOW,
                    NOW + timedelta(minutes=10),
                    600,
                    1,
                    NOW,
                    status="running",
                )
                repo.close()
                with run_lock(lock_path):
                    with (
                        patch(
                            "fetch.run_lock",
                            new=lambda: run_lock(lock_path),
                        ),
                        patch(
                            "fetch.sys.argv",
                            [
                                "fetch.py",
                                "behavior",
                                "run-session",
                                "--session-id",
                                str(session["id"]),
                            ],
                        ),
                        patch("fetch._dispatch") as mock_dispatch,
                        patch("builtins.print") as mock_print,
                    ):
                        code = fetch.main()
                self.assertEqual(code, 1)
                mock_dispatch.assert_not_called()
                self.assertTrue(
                    any("跳过" in str(call) for call in mock_print.call_args_list)
                )
                repo = BehaviorRepository(db_path)
                try:
                    stored = repo.get_session(session["id"])
                finally:
                    repo.close()
                self.assertEqual(stored["status"], "missed")
                self.assertEqual(stored["end_reason"], "run_lock")

    def test_random_compatibility_dispatches_behavior(self):
        with TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / "run.lock"
            with (
                patch(
                    "fetch.run_lock",
                    new=lambda: run_lock(lock_path),
                ),
                patch.object(fetch.sys, "argv", ["fetch.py", "random", "2"]),
                patch(
                    "fetch.cmd_random_interact",
                    new=AsyncMock(return_value=0),
                ) as mock_random,
            ):
                code = fetch.main()
        self.assertEqual(code, 0)
        mock_random.assert_awaited_once_with(2)

    def test_main_under_lock_dispatch_return_value(self):
        with TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / "run.lock"
            with (
                patch(
                    "fetch.run_lock",
                    new=lambda: run_lock(lock_path),
                ),
                patch.object(fetch.sys, "argv", ["fetch.py", "behavior", "status"]),
                patch("fetch._dispatch", return_value=0) as mock_dispatch,
            ):
                code = fetch.main()
        self.assertEqual(code, 0)
        mock_dispatch.assert_called_once_with("behavior")


if __name__ == "__main__":
    unittest.main()
