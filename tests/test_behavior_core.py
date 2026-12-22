import random
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from tests.behavior_helpers import (
    FakeClient,
    FakeClock,
    FixedRng,
    make_homepage_item,
    make_profile,
    make_video,
    noop_request,
)
from bilibili_lottery.behavior.actions import (
    ACTION_ORDER,
    ActionService,
    choose_comment,
)
from bilibili_lottery.behavior.comments import classify_content, valid_templates
from bilibili_lottery.behavior.content import (
    ContentService,
    parse_duration,
    parse_follow_feed,
    parse_homepage,
    parse_search,
)
from bilibili_lottery.behavior.context import SessionApi
from bilibili_lottery.behavior.errors import CircuitBroken, classify_error
from bilibili_lottery.behavior.planner import BehaviorPlanner
from bilibili_lottery.behavior.profile import ProfileService, build_profile
from bilibili_lottery.behavior.repository import BehaviorRepository
from bilibili_lottery.behavior.settings import (
    BehaviorSettings,
    effective_targets,
    load_settings,
)
from bilibili_lottery.behavior.timeutil import date_str

NOW = datetime(2026, 12, 19, 7, 0)


class SettingsTests(unittest.TestCase):
    def test_defaults_and_limit_clamping(self):
        config = SimpleNamespace(
            BEHAVIOR_DAILY_LIMITS={
                "view": 10,
                "like": 999,
                "coin": -2,
                "unknown": 5,
            },
            BEHAVIOR_ACTIONS=["like", "coin", "unknown"],
            BEHAVIOR_INTEREST_KEYWORDS="编程, 科技",
            BEHAVIOR_INTEREST_TIDS=[188, "bad", 4],
            BEHAVIOR_INTEREST_UPS=[555],
            BEHAVIOR_EXCLUDE_KEYWORDS=["广告"],
            BEHAVIOR_EXCLUDE_UPS=[777],
            TARGET_UID=123,
            TARGET_UIDS=[456],
            FLAT_FORWARD_UIDS=[789],
            EXCLUDE_UIDS=[321],
            BEHAVIOR_MIN_COIN_RESERVE=5,
            BEHAVIOR_WATCH_HISTORY=False,
        )
        settings = load_settings(config=config, env={})
        self.assertEqual(settings.daily_limits["view"], 10)
        self.assertEqual(settings.daily_limits["like"], 12)
        self.assertEqual(settings.daily_limits["coin"], 0)
        self.assertEqual(settings.daily_limits["favorite"], 3)
        self.assertEqual(settings.actions, {"like", "coin"})
        self.assertEqual(settings.interest_keywords, ["编程", "科技"])
        self.assertEqual(settings.interest_tids, {188, 4})
        self.assertEqual(settings.interest_ups, {555})
        self.assertIn("抽奖", settings.exclude_keywords)
        self.assertIn("广告", settings.exclude_keywords)
        self.assertEqual(settings.exclude_ups, {777, 321})
        self.assertEqual(settings.target_uids, {123, 456})
        self.assertEqual(settings.flat_forward_uids, {789})
        self.assertEqual(settings.min_coin_reserve, 5)
        self.assertFalse(settings.watch_history)

    def test_repost_daily_default_and_clamp(self):
        settings = load_settings(config=SimpleNamespace(), env={})
        self.assertEqual(settings.repost_daily, 2)
        self.assertEqual(settings.daily_limits["repost"], 3)

        settings = load_settings(
            config=SimpleNamespace(BEHAVIOR_REPOST_DAILY=5), env={}
        )
        self.assertEqual(settings.repost_daily, 3)

        settings = load_settings(
            config=SimpleNamespace(
                BEHAVIOR_REPOST_DAILY=5,
                BEHAVIOR_DAILY_LIMITS={"repost": 1},
            ),
            env={},
        )
        self.assertEqual(settings.repost_daily, 1)

        settings = load_settings(
            config=SimpleNamespace(BEHAVIOR_REPOST_DAILY=-1), env={}
        )
        self.assertEqual(settings.repost_daily, 0)

    def test_disable_aliases_and_dry_run_env(self):
        for alias in ("random-interact", "account-behavior"):
            settings = load_settings(
                config=SimpleNamespace(),
                env={"BILI_DISABLE_JOBS": alias},
            )
            self.assertFalse(settings.enabled)
        settings = load_settings(
            config=SimpleNamespace(BEHAVIOR_ENABLED=False),
            env={},
        )
        self.assertFalse(settings.enabled)
        settings = load_settings(
            config=SimpleNamespace(),
            env={"BILI_BEHAVIOR_DRY_RUN": "1"},
        )
        self.assertTrue(settings.dry_run)

    def test_effective_targets_cold_start(self):
        settings = BehaviorSettings(
            actions={"like", "coin", "favorite", "comment", "repost", "follow"},
            daily_limits={
                "view": 40, "like": 12, "coin": 3, "favorite": 3,
                "comment": 2, "repost": 1, "follow": 1,
            },
        )
        targets = {"view": 30, "like": 10, "coin": 3, "favorite": 3,
                   "comment": 2, "repost": 1, "follow": 1}
        effective = effective_targets(targets, settings, cold_start=True)
        self.assertEqual(effective["view"], 30)
        self.assertEqual(effective["like"], 10)
        for key in ("coin", "favorite", "comment", "repost", "follow"):
            self.assertEqual(effective[key], 0)
        settings.actions = {"like"}
        effective = effective_targets(targets, settings, cold_start=False)
        self.assertEqual(effective["like"], 10)
        self.assertEqual(effective["coin"], 0)


class PlannerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.repo = BehaviorRepository(Path(self.tmp.name) / "behavior.db")
        self.settings = BehaviorSettings()

    def tearDown(self):
        self.repo.close()
        self.tmp.cleanup()

    def test_daily_plan_constraints_and_restart_persistence(self):
        planner = BehaviorPlanner(self.repo, self.settings, rng=random.Random(7))
        plan, sessions = planner.ensure_daily_plan("2026-12-19", NOW)
        self.assertIn(len(sessions), (2, 3, 4))
        day = datetime(2026, 12, 19)
        fixed = [(9, 0), (10, 0), (12, 0), (14, 50), (21, 0)]
        starts = []
        for session in sessions:
            start = datetime.fromisoformat(session["planned_start"])
            end = datetime.fromisoformat(session["planned_end"])
            starts.append(start)
            self.assertGreaterEqual(start, day + timedelta(hours=8))
            self.assertLessEqual(end, day + timedelta(hours=23, minutes=30))
            self.assertGreaterEqual(session["target_duration"], 8 * 60)
            self.assertLessEqual(session["target_duration"], 20 * 60)
            start_minutes = (start - day).total_seconds() / 60.0
            for hour, minute in fixed:
                fixed_minutes = hour * 60 + minute
                self.assertGreaterEqual(
                    abs(start_minutes - fixed_minutes), 25
                )
        for previous, current in zip(starts, starts[1:]):
            self.assertGreaterEqual((current - previous).total_seconds(), 90 * 60)
        for key, upper in plan["targets"].items():
            self.assertGreaterEqual(upper, 0)
            self.assertLessEqual(upper, self.settings.daily_limits[key])

        planner2 = BehaviorPlanner(self.repo, self.settings, rng=random.Random(1))
        plan2, sessions2 = planner2.ensure_daily_plan("2026-12-19", NOW)
        self.assertEqual(plan2["targets"], plan["targets"])
        self.assertEqual(
            [(s["id"], s["planned_start"], s["target_duration"]) for s in sessions2],
            [(s["id"], s["planned_start"], s["target_duration"]) for s in sessions],
        )

    def test_daily_sessions_split_view_target(self):
        planner = BehaviorPlanner(
            self.repo, self.settings, rng=random.Random(8)
        )
        plan, sessions = planner.ensure_daily_plan("2026-12-20", NOW)
        quotas = [session["max_items"] for session in sessions]
        self.assertEqual(sum(quotas), plan["targets"]["view"])
        self.assertTrue(all(quota > 0 for quota in quotas))
        self.assertLessEqual(max(quotas) - min(quotas), 1)

    def test_many_seeds_satisfy_window_blackout_and_gap(self):
        for seed in range(15):
            date_text = f"2027-01-{seed + 1:02d}"
            planner = BehaviorPlanner(
                self.repo, self.settings, rng=random.Random(seed)
            )
            _, sessions = planner.ensure_daily_plan(
                date_text, datetime(2027, 1, 1, 7, 0)
            )
            self.assertTrue(sessions)
            day = datetime.fromisoformat(date_text)
            starts = [datetime.fromisoformat(s["planned_start"]) for s in sessions]
            for session in sessions:
                start = datetime.fromisoformat(session["planned_start"])
                end = datetime.fromisoformat(session["planned_end"])
                self.assertLessEqual(
                    end, day + timedelta(hours=23, minutes=30)
                )
                minutes = (start - day).total_seconds() / 60
                for hour, minute in ((9, 0), (10, 0), (12, 0), (14, 50), (21, 0)):
                    self.assertGreaterEqual(abs(minutes - (hour * 60 + minute)), 25)
            for left, right in zip(starts, starts[1:]):
                self.assertGreaterEqual((right - left).total_seconds(), 90 * 60)

    def test_targets_cold_start_and_disabled_actions(self):
        settings = BehaviorSettings(
            actions={"like"},
            daily_limits={
                "view": 20, "like": 5, "coin": 0, "favorite": 3,
                "comment": 2, "repost": 1, "follow": 1,
            },
        )
        planner = BehaviorPlanner(self.repo, settings, rng=random.Random(3))
        targets = planner.sample_targets(cold_start=False)
        self.assertEqual(targets["coin"], 0)
        self.assertEqual(targets["favorite"], 0)
        self.assertLessEqual(targets["view"], 20)
        self.assertLessEqual(targets["like"], 5)
        cold = planner.sample_targets(cold_start=True)
        self.assertGreaterEqual(cold["view"], 0)
        self.assertLessEqual(cold["like"], 5)
        for key in ("coin", "favorite", "comment", "repost", "follow"):
            self.assertEqual(cold[key], 0)

    def test_repost_target_is_fixed_and_clamped(self):
        settings = BehaviorSettings(repost_daily=2)
        planner = BehaviorPlanner(self.repo, settings, rng=random.Random(4))
        self.assertEqual(planner.sample_targets(cold_start=False)["repost"], 2)

        settings.daily_limits["repost"] = 1
        self.assertEqual(planner.sample_targets(cold_start=False)["repost"], 1)

        settings.actions.discard("repost")
        self.assertEqual(planner.sample_targets(cold_start=False)["repost"], 0)

        settings.actions.add("repost")
        self.assertEqual(planner.sample_targets(cold_start=True)["repost"], 0)

    def test_missed_overdue_and_stale_running(self):
        plan, sessions = BehaviorPlanner(self.repo, self.settings, rng=random.Random(1)).ensure_daily_plan(
            "2026-12-19", NOW
        )
        session = sessions[0]
        start = NOW.replace(hour=8, minute=0, second=0, microsecond=0)
        overdue = self.repo.create_session(
            "2026-12-19",
            start,
            start + timedelta(minutes=10),
            600,
            10,
            NOW,
        )
        self.assertEqual(
            self.repo.mark_missed_sessions(start + timedelta(minutes=16), 15),
            1,
        )
        self.assertEqual(
            self.repo.get_session(overdue["id"])["status"], "missed"
        )
        stale = self.repo.create_session(
            "2026-12-19",
            start,
            start + timedelta(minutes=10),
            600,
            10,
            start,
            status="running",
        )
        self.assertEqual(
            self.repo.mark_stale_running_failed(start + timedelta(minutes=31), 30),
            1,
        )
        self.assertEqual(self.repo.get_session(stale["id"])["status"], "failed")
        self.assertEqual(
            self.repo.get_session(stale["id"])["end_reason"], "stale_running"
        )
        fresh = self.repo.create_session(
            "2026-12-19",
            start,
            start + timedelta(minutes=10),
            600,
            10,
            start,
            status="running",
        )
        self.assertEqual(
            self.repo.mark_stale_running_failed(start + timedelta(minutes=29), 30),
            0,
        )
        self.assertEqual(self.repo.get_session(fresh["id"])["status"], "running")

    def test_immediate_session_respects_count_and_daily_limit(self):
        planner = BehaviorPlanner(self.repo, self.settings, rng=random.Random(5))
        plan, session = planner.create_immediate_session(count=100, now=NOW)
        self.assertEqual(
            session["max_items"],
            min(100, plan["targets"]["view"]),
        )
        _, limited = planner.create_immediate_session(count=2, now=NOW)
        self.assertEqual(limited["max_items"], 2)
        self.assertEqual(
            limited["target_duration"],
            int(
                (
                    datetime.fromisoformat(limited["planned_end"])
                    - datetime.fromisoformat(limited["planned_start"])
                ).total_seconds()
            ),
        )


class ProfileTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.repo = BehaviorRepository(Path(self.tmp.name) / "behavior.db")

    def tearDown(self):
        self.repo.close()
        self.tmp.cleanup()

    async def test_profile_weights_limits_and_exclusions(self):
        client = FakeClient()
        client.history_pages = [
            {
                "list": [
                    {
                        "title": f"编程教程 第{index}期",
                        "tag_name": "编程, 技术",
                        "history": {
                            "bvid": f"BVH{index:08d}",
                            "business": "archive",
                            "oid": index,
                        },
                        "author_mid": 100 + index % 5,
                        "author_name": "作者",
                        "tid": 188,
                        "view_at": 1797000000 + index,
                    }
                    for index in range(100)
                ]
            },
            {
                "list": [
                    {
                        "title": "编程实战",
                        "tag_name": "编程",
                        "history": {
                            "bvid": f"BVH{100 + index:07d}",
                            "business": "archive",
                        },
                        "author_mid": 200,
                        "tid": 188,
                    }
                    for index in range(20)
                ]
            },
        ]
        client.followings = {
            "list": [
                {"mid": 500 + index, "uname": f"UP{index}"}
                for index in range(15)
            ]
        }
        folder_items = {
            1: [
                {"medias": [
                    {
                        "bvid": f"BVF1{index:07d}",
                        "id": index,
                        "title": "收藏的编程视频",
                        "upper": {"mid": 300, "name": "收藏UP"},
                        "tid": 188,
                    }
                    for index in range(page * 20, page * 20 + 20)
                ]}
                if page < 3 else {"medias": []}
                for page in range(1, 4)
            ],
            2: [{"medias": []}],
            3: [{"medias": []}],
        }
        folder_items[1] = [
            {"medias": [
                {
                    "bvid": f"BVF1{index:07d}",
                    "id": index,
                    "title": "收藏的编程视频",
                    "upper": {"mid": 300, "name": "收藏UP"},
                    "tid": 188,
                }
                for index in range(20)
            ]},
            {"medias": [
                {
                    "bvid": f"BVF1{20 + index:06d}",
                    "id": 20 + index,
                    "title": "收藏的编程视频",
                    "upper": {"mid": 300, "name": "收藏UP"},
                    "tid": 188,
                }
                for index in range(20)
            ]},
            {"medias": [
                {
                    "bvid": f"BVF1{40 + index:06d}",
                    "id": 40 + index,
                    "title": "收藏的编程视频",
                    "upper": {"mid": 300, "name": "收藏UP"},
                    "tid": 188,
                }
                for index in range(10)
            ]},
        ]
        client.favorite_folders = {
            "list": [
                {"id": 1, "title": "默认收藏夹", "default": 1},
                {"id": 2, "title": "第二收藏夹"},
                {"id": 3, "title": "第三收藏夹"},
            ]
        }
        client.favorite_contents = folder_items
        settings = BehaviorSettings(
            interest_keywords=["编程"],
            interest_tids={188},
            interest_ups={555},
            exclude_ups={777},
            target_uids={123},
            flat_forward_uids={456},
            exclude_keywords=["抽奖", "广告"],
        )
        profile, all_failed = await build_profile(
            client, noop_request, settings, NOW, self_uid="999"
        )
        self.assertFalse(all_failed)
        self.assertFalse(profile["cold_start"])
        self.assertEqual(
            profile["signal_count"],
            120 + 15 + 50 + 3,
        )
        self.assertGreaterEqual(profile["keywords"]["编程"], 2.0)
        self.assertGreaterEqual(profile["tids"]["188"], 2.0)
        self.assertEqual(profile["preferred_ups"]["555"], 2.0)
        self.assertIn("999", profile["excluded_uids"])
        self.assertIn("123", profile["excluded_uids"])
        self.assertIn("456", profile["excluded_uids"])
        self.assertIn("777", profile["excluded_uids"])
        self.assertIn("广告", profile["exclude_keywords"])
        self.assertEqual(profile["sources"]["history"]["count"], 120)
        self.assertEqual(profile["sources"]["followings"]["count"], 15)
        self.assertEqual(profile["sources"]["favorites"]["count"], 50)
        history_calls = [
            call for call in client.read_calls if call[0] == "get_self_history"
        ]
        self.assertEqual(len(history_calls), 2)
        folder_calls = [
            call for call in client.read_calls
            if call[0] == "get_video_favorite_content"
        ]
        self.assertLessEqual(len(folder_calls), 3)
        self.assertNotIn(3, [call[1][0] for call in folder_calls])

    async def test_cold_start_threshold(self):
        client = FakeClient()
        settings = BehaviorSettings(interest_keywords=["编程"])
        profile, all_failed = await build_profile(
            client, noop_request, settings, NOW, self_uid="999"
        )
        self.assertFalse(all_failed)
        self.assertEqual(profile["signal_count"], 1)
        self.assertTrue(profile["cold_start"])
        self.assertEqual(profile["sources"]["history"]["count"], 0)

    async def test_partial_failure_saves_partial_profile(self):
        client = FakeClient()
        client.read_errors["get_self_history"] = RuntimeError("timeout")
        client.followings = {"list": [{"mid": 1, "uname": "A"}]}
        settings = BehaviorSettings(interest_keywords=["编程"])
        profile, all_failed = await build_profile(
            client, noop_request, settings, NOW, self_uid="999"
        )
        self.assertFalse(all_failed)
        self.assertFalse(profile["sources"]["history"]["ok"])
        self.assertEqual(profile["sources"]["history"]["error"], "timeout")
        self.assertTrue(profile["sources"]["followings"]["ok"])
        self.assertEqual(profile["sources"]["followings"]["count"], 1)

    async def test_all_failed_reuses_previous_snapshot_once_per_day(self):
        previous = make_profile(keywords={"旧兴趣": 2.0})
        self.repo.save_profile("2026-12-18", previous, NOW - timedelta(days=1))
        client = FakeClient()
        for name in (
            "get_self_history",
            "get_user_followings",
            "get_video_favorite_folders",
        ):
            client.read_errors[name] = RuntimeError("network down")
        service = ProfileService(
            self.repo, BehaviorSettings(), client, noop_request, self_uid="999"
        )
        profile, refreshed = await service.ensure_profile(
            "2026-12-19", NOW
        )
        self.assertTrue(refreshed)
        self.assertTrue(profile.get("reused_previous"))
        self.assertEqual(profile["keywords"], {"旧兴趣": 2.0})
        calls_before = len(client.read_calls)
        cached, refreshed_again = await service.ensure_profile(
            "2026-12-19", NOW
        )
        self.assertFalse(refreshed_again)
        self.assertEqual(cached["keywords"], {"旧兴趣": 2.0})
        self.assertEqual(len(client.read_calls), calls_before)

    async def test_profile_refreshes_once_per_day(self):
        client = FakeClient()
        client.followings = {"list": [{"mid": 1, "uname": "A"}]}
        service = ProfileService(
            self.repo,
            BehaviorSettings(interest_keywords=["编程"]),
            client,
            noop_request,
            self_uid="999",
        )
        profile, refreshed = await service.ensure_profile("2026-12-19", NOW)
        self.assertTrue(refreshed)
        # 配置关键词 + 1 关注 = 2 < 10
        self.assertTrue(profile["cold_start"])


class ContentTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.repo = BehaviorRepository(Path(self.tmp.name) / "behavior.db")
        self.settings = BehaviorSettings()
        self.profile = make_profile()

    def tearDown(self):
        self.repo.close()
        self.tmp.cleanup()

    async def test_refresh_filters_sources_detail_cap_and_search(self):
        client = FakeClient()
        bvids = [f"BV100000000{index}" for index in range(1, 7)]
        client.homepage = {
            "item": [
                make_homepage_item(bvids[0], title="编程入门", mid=100),
                make_homepage_item(
                    bvids[1], title="编程进阶", mid=777
                ),
                make_homepage_item(
                    bvids[2], title="抽奖福利", mid=101
                ),
                make_homepage_item(
                    bvids[3], title="推广内容", mid=102, is_ad=True
                ),
                {"title": "缺少 BV", "owner": {"mid": 103}},
            ]
        }
        client.follow_feed = {
            "items": [
                {
                    "id_str": "3001",
                    "modules": {
                        "module_author": {
                            "mid": 104,
                            "name": "关注UP",
                            "pub_ts": 1797000000,
                        },
                        "module_dynamic": {
                            "type": "DYNAMIC_TYPE_AV",
                            "major": {
                                "archive": {
                                    "bvid": bvids[4],
                                    "aid": 5,
                                    "title": "编程实战",
                                    "desc": "关注流视频",
                                    "duration": 300,
                                    "tid": 188,
                                    "tag": "编程",
                                }
                            },
                        },
                    },
                },
                {
                    "id_str": "3002",
                    "modules": {
                        "module_author": {
                            "mid": 105,
                            "name": "动态UP",
                            "pub_ts": 1797000000,
                        },
                        "module_dynamic": {
                            "type": "DYNAMIC_TYPE_WORD",
                            "major": {
                                "opus": {
                                    "summary": {"text": "今天分享一些编程心得"}
                                }
                            },
                        },
                    },
                },
                {
                    "id_str": "3003",
                    "modules": {
                        "module_author": {"mid": 106, "name": "直播UP"},
                        "module_dynamic": {
                            "type": "DYNAMIC_TYPE_LIVE_RCMD",
                            "major": {},
                        },
                    },
                },
            ]
        }
        client.hot_dynamics = [
            {
                "id_str": "3999",
                "modules": {
                    "module_author": {"mid": 107, "name": "热门UP"},
                    "module_dynamic": {
                        "type": "DYNAMIC_TYPE_WORD",
                        "desc": {"text": "热门补充动态"},
                    },
                },
            }
        ]
        client.search_results["编程"] = {
            "result": [
                {
                    "bvid": bvids[5],
                    "aid": 6,
                    "title": "搜索结果编程视频",
                    "description": "desc",
                    "author": "搜索UP",
                    "mid": 108,
                    "typeid": 188,
                    "duration": "02:30",
                    "pubdate": 1797000000,
                    "tag": "编程",
                },
                {
                    "bvid": "BV9999999999",
                    "title": "直播结果",
                    "type": "live",
                },
            ]
        }
        for bvid in bvids:
            client.video_infos[bvid] = make_video(
                bvid, title="编程视频", author_uid="100"
            )
            client.video_tags[bvid] = [{"tag_name": "编程"}]
        self.repo.create_plan("2026-12-19", {"view": 30}, NOW)
        service = ContentService(
            self.repo,
            BehaviorSettings(interest_keywords=["编程"]),
            client,
            noop_request,
            self.profile,
            random.Random(1),
        )
        result = await service.refresh(NOW, required_count=10, force=True)
        available = self.repo.get_available_content()
        titles = [item["title"] for item in available]
        self.assertNotIn("抽奖福利", titles)
        self.assertNotIn("推广内容", titles)
        self.assertNotIn("热门补充动态", titles)
        self.assertNotIn("直播结果", titles)
        self.assertNotIn("缺少 BV", titles)
        self.assertGreaterEqual(result["added"], 4)
        self.assertEqual(
            self.repo.get_plan("2026-12-19")["search_count"], 1
        )
        self.assertEqual(
            len([
                call for call in client.read_calls
                if call[0] == "search_videos"
            ]), 1)
        detail_calls = [
            call for call in client.read_calls if call[0] == "get_video_info"
        ]
        tag_calls = [
            call for call in client.read_calls if call[0] == "get_video_tags"
        ]
        self.assertLessEqual(len(detail_calls), 10)
        self.assertLessEqual(len(tag_calls), 3)
        hot_calls = [
            call for call in client.read_calls if call[0] == "get_hot_dynamics"
        ]
        self.assertEqual(len(hot_calls), 0)
        dynamic_items = self.repo.get_available_content("dynamic")
        self.assertEqual(len(dynamic_items), 1)
        for item in available:
            self.assertGreater(item["score"], 0)
            self.assertGreaterEqual(item["match_score"], 0)
            self.assertNotEqual(item["author_uid"], "777")
            self.assertNotEqual(item["author_uid"], "999")

    async def test_low_water_skips_refresh(self):
        for index in range(15):
            self.repo.upsert_content({
                "item_type": "video",
                "content_id": f"BV{index:010d}",
                "bvid": f"BV{index:010d}",
                "title": f"视频{index}",
                "score": 1.0,
            })
        client = FakeClient()
        settings = BehaviorSettings(repost_daily=0)
        service = ContentService(
            self.repo, settings, client, noop_request,
            self.profile, random.Random(1),
        )
        result = await service.refresh(NOW, required_count=5)
        self.assertFalse(result["refreshed"])
        self.assertEqual(client.read_calls, [])

    async def test_refresh_when_repost_dynamic_quota_low(self):
        for index in range(15):
            self.repo.upsert_content({
                "item_type": "video",
                "content_id": f"BV{index:010d}",
                "bvid": f"BV{index:010d}",
                "title": f"视频{index}",
                "score": 1.0,
            })
        client = FakeClient()
        service = ContentService(
            self.repo, self.settings, client, noop_request,
            self.profile, random.Random(1),
        )
        result = await service.refresh(NOW, required_count=5)
        self.assertTrue(result["refreshed"])
        read_names = [call[0] for call in client.read_calls]
        self.assertIn("get_homepage_videos", read_names)
        self.assertIn("get_follow_feed_page", read_names)
        self.assertIn("get_hot_dynamics", read_names)

    def test_select_items_includes_dynamic_for_repost(self):
        for index in range(20):
            self.repo.upsert_content({
                "item_type": "video",
                "content_id": f"BV{index:010d}",
                "bvid": f"BV{index:010d}",
                "title": f"视频{index}",
                "score": 1.0,
            })
        for index in range(2):
            self.repo.upsert_content({
                "item_type": "dynamic",
                "content_id": f"D{index}",
                "dynamic_id": f"D{index}",
                "title": f"普通动态{index}",
                "score": 0.05,
            })
        service = ContentService(
            self.repo, self.settings, FakeClient(), noop_request,
            self.profile, random.Random(1),
        )
        selected = service.select_items(10)
        self.assertTrue(
            any(item["item_type"] == "dynamic" for item in selected)
        )

    async def test_detail_and_tag_budgets(self):
        client = FakeClient()
        items = []
        for index in range(15):
            bvid = f"BV2{index:09d}"
            items.append(make_homepage_item(bvid, title=f"编程视频{index}"))
            client.video_infos[bvid] = make_video(bvid)
        client.homepage = {"item": items}
        self.repo.create_plan("2026-12-19", {"view": 30}, NOW)
        service = ContentService(
            self.repo,
            BehaviorSettings(interest_keywords=[], actions=set()),
            client,
            noop_request,
            make_profile(cold_start=True, keywords={"编程": 1.0}),
            random.Random(2),
        )
        await service.refresh(NOW, required_count=15, force=True)
        detail_calls = [
            call for call in client.read_calls if call[0] == "get_video_info"
        ]
        tag_calls = [
            call for call in client.read_calls if call[0] == "get_video_tags"
        ]
        self.assertEqual(len(detail_calls), 10)
        self.assertEqual(len(tag_calls), 3)

    async def test_search_respects_daily_limit(self):
        client = FakeClient()
        self.repo.create_plan("2026-12-19", {"view": 30}, NOW)
        settings = BehaviorSettings(
            interest_keywords=["a", "b", "c"],
            actions=set(),
        )
        service = ContentService(
            self.repo,
            settings,
            client,
            noop_request,
            make_profile(cold_start=True),
            random.Random(1),
        )
        await service.refresh(NOW, required_count=10, force=True)
        await service.refresh(NOW, required_count=10, force=True)
        search_calls = [
            call for call in client.read_calls if call[0] == "search_videos"
        ]
        self.assertEqual(len(search_calls), 2)
        self.assertEqual(self.repo.get_search_count("2026-12-19"), 2)

    def test_selection_diversity_and_dynamic_fraction(self):
        authors = ["1", "2", "3", "4", "1", "2", "3", "4", "5", "6"]
        for index in range(10):
            bvid = f"BV3{index:09d}"
            self.repo.upsert_content({
                "item_type": "video",
                "content_id": bvid,
                "bvid": bvid,
                "title": f"视频{index}",
                "author_uid": authors[index],
                "tid": 188 if index % 2 == 0 else 4,
                "score": 10 - index,
                "match_score": 0.5,
            }, NOW)
        for index in range(4):
            self.repo.upsert_content({
                "item_type": "dynamic",
                "content_id": f"D{index}",
                "dynamic_id": f"D{index}",
                "title": f"动态{index}",
                "author_uid": f"9{index}",
                "tid": 0,
                "score": 20 - index,
                "match_score": 0.7,
            }, NOW)
        service = ContentService(
            self.repo, self.settings, FakeClient(), noop_request,
            self.profile, random.Random(4),
        )
        selected = service.select_items(8)
        self.assertEqual(len(selected), 8)
        for left, right in zip(selected, selected[1:]):
            self.assertNotEqual(left["author_uid"], right["author_uid"])
        for index in range(len(selected) - 2):
            window = selected[index:index + 3]
            tids = [item["tid"] for item in window]
            self.assertLessEqual(max(tids.count(tid) for tid in set(tids)), 2)
        dynamics = [item for item in selected if item["item_type"] == "dynamic"]
        self.assertLessEqual(len(dynamics), 2)

    async def test_thirty_day_dedup_and_prune(self):
        client = FakeClient()
        bvid = "BV4000000001"
        client.homepage = {"item": [make_homepage_item(bvid, title="编程视频")]}
        client.video_infos[bvid] = make_video(bvid)
        service = ContentService(
            self.repo,
            BehaviorSettings(interest_keywords=[], actions=set()),
            client,
            noop_request,
            make_profile(cold_start=True),
            random.Random(1),
        )
        await service.refresh(NOW, required_count=1, force=True)
        self.assertEqual(self.repo.count_available(), 1)
        self.repo.mark_content_consumed("video", bvid, NOW)
        calls_before = len(client.read_calls)
        await service.refresh(NOW, required_count=1, force=True)
        self.assertEqual(self.repo.count_available(), 0)
        detail_calls = [
            call for call in client.read_calls[calls_before:]
            if call[0] == "get_video_info"
        ]
        self.assertEqual(detail_calls, [])

        later = NOW + timedelta(days=31)
        await service.refresh(later, required_count=1, force=True)
        self.assertEqual(self.repo.count_available(), 1)
        # 已消费旧记录被清理后重新入池
        self.assertEqual(self.repo.get_content("video", bvid)["status"], "available")

    def test_prune_pool_limit_and_retention(self):
        old = NOW - timedelta(days=31)
        self.repo.upsert_content({
            "item_type": "video", "content_id": "old", "bvid": "old",
            "title": "旧", "score": 100,
        }, old)
        self.repo.mark_content_consumed("video", "old", old)
        recent = NOW - timedelta(days=5)
        self.repo.upsert_content({
            "item_type": "video", "content_id": "recent", "bvid": "recent",
            "title": "新", "score": 100,
        }, recent)
        self.repo.mark_content_consumed("video", "recent", recent)
        self.repo.prune_content(NOW)
        self.assertIsNone(self.repo.get_content("video", "old"))
        self.assertIsNotNone(self.repo.get_content("video", "recent"))
        for index in range(305):
            bvid = f"BV5{index:09d}"
            self.repo.upsert_content({
                "item_type": "video",
                "content_id": bvid,
                "bvid": bvid,
                "title": f"视频{index}",
                "score": index,
            }, NOW)
        self.repo.prune_content(NOW, limit=300)
        self.assertEqual(self.repo.count_available(), 300)
        self.assertIsNone(self.repo.get_content("video", "BV5000000000"))
        self.assertIsNotNone(self.repo.get_content("video", "BV5000000304"))

    def test_content_parsers(self):
        self.assertEqual(parse_duration("02:30"), 150)
        self.assertEqual(parse_duration("1:02:03"), 3723)
        self.assertEqual(parse_duration(75), 75)
        self.assertEqual(
            parse_homepage({
                "item": [
                    {"bvid": "BV1000000001", "title": "<em>标题</em>", "owner": {"mid": 1}},
                    {"bvid": "BV1000000002", "is_ad": True},
                ]
            })[0]["title"],
            "标题",
        )
        self.assertEqual(
            parse_search({
                "result": [{"bvid": "BV1000000003", "title": "<em>搜索</em>", "type": "video"}]
            })[0]["title"],
            "搜索",
        )
        self.assertEqual(parse_follow_feed({"items": []}), [])


class CommentTests(unittest.TestCase):
    def test_categories_and_template_length(self):
        self.assertEqual(classify_content(188, [], ""), "tech")
        self.assertEqual(classify_content(4, [], ""), "game")
        self.assertEqual(classify_content(0, ["音乐"], ""), "music")
        self.assertEqual(classify_content(0, [], "今天做美食"), "food")
        self.assertEqual(classify_content(999, [], "普通内容"), "general")
        for category in (
            "general", "tech", "game", "anime", "music", "food", "life", "funny"
        ):
            for text in valid_templates(category):
                self.assertGreaterEqual(len(text), 4)
                self.assertLessEqual(len(text), 20)
                self.assertNotIn("@", text)
                self.assertNotIn("#", text)
                self.assertNotIn("http", text)

    def test_choose_comment_avoids_recent_and_prefers_low_usage(self):
        with TemporaryDirectory() as tmp:
            repo = BehaviorRepository(Path(tmp) / "behavior.db")
            try:
                content = {
                    "item_type": "video",
                    "title": "编程入门",
                    "tags": ["编程"],
                    "tid": 188,
                }
                now = datetime(2026, 12, 19, 10, 0)
                recent_text = valid_templates("tech")[0]
                repo.reserve_action(1, "video", "a", "comment", now=now, comment_text=recent_text)
                repo.reserve_action(1, "video", "b", "comment", now=now, comment_text=recent_text)
                chosen = choose_comment(repo, FixedRng(choice_value=None), content, now)
                self.assertNotEqual(chosen, recent_text)
                self.assertIn(chosen, valid_templates("tech"))
                usage = repo.get_comment_template_usage(now)
                self.assertGreaterEqual(usage.get(chosen, 0), 0)
            finally:
                repo.close()


class ActionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.repo = BehaviorRepository(Path(self.tmp.name) / "behavior.db")
        self.now = datetime(2026, 12, 19, 10, 0)
        self.plan_date = "2026-12-19"
        self.repo.create_plan(
            self.plan_date,
            {"view": 40, "like": 12, "coin": 3, "favorite": 3,
             "comment": 2, "repost": 1, "follow": 1},
            self.now,
        )
        self.session = self.repo.create_session(
            self.plan_date,
            self.now,
            self.now + timedelta(minutes=10),
            600,
            10,
            self.now,
            status="running",
        )
        self.settings = BehaviorSettings()
        self.profile = make_profile(following_uids=[])
        self.client = FakeClient()
        self.clock = FakeClock(self.now)

    def tearDown(self):
        self.repo.close()
        self.tmp.cleanup()

    def _service(self, profile=None, rng=None):
        targets = {
            "view": 40, "like": 12, "coin": 3, "favorite": 3,
            "comment": 2, "repost": 1, "follow": 1,
        }
        ctx = SessionApi(
            self.repo,
            self.plan_date,
            self.session["id"],
            settings=self.settings,
            clock=self.clock,
            sleep=self.clock.sleep,
            monotonic=self.clock.monotonic,
            min_interval=0,
        )
        return ctx, ActionService(
            self.repo,
            self.settings,
            self.client,
            ctx.request,
            profile or self.profile,
            targets,
            self.session["id"],
            self.plan_date,
            rng or FixedRng(0.0),
            self.clock,
        )

    @staticmethod
    def _video(content_id="BV6000000001", match=1.0, tid=188):
        return {
            "item_type": "video",
            "content_id": content_id,
            "bvid": content_id,
            "dynamic_id": "",
            "title": "编程入门",
            "tags": ["编程"],
            "tid": tid,
            "match_score": match,
            "duration": 120,
            "author_uid": "100",
        }

    @staticmethod
    def _dynamic(content_id="7001", match=0.8):
        return {
            "item_type": "dynamic",
            "content_id": content_id,
            "bvid": "",
            "dynamic_id": content_id,
            "title": "编程动态",
            "tags": [],
            "tid": 0,
            "match_score": match,
            "duration": 0,
            "author_uid": "101",
        }

    def test_action_log_idempotency_and_quota_statuses(self):
        first = self.repo.reserve_action(
            self.session["id"], "video", "BV1", "like", now=self.now
        )
        self.assertIsNotNone(first)
        self.assertIsNone(
            self.repo.reserve_action(
                self.session["id"], "video", "BV1", "like", now=self.now
            )
        )
        self.assertEqual(self.repo.count_daily_action(self.plan_date, "like"), 1)
        self.repo.update_action(first, "success", None, self.now)
        pending = self.repo.reserve_action(
            self.session["id"], "video", "BV2", "like", now=self.now
        )
        success = self.repo.reserve_action(
            self.session["id"], "video", "BV3", "like", now=self.now
        )
        unknown = self.repo.reserve_action(
            self.session["id"], "video", "BV4", "like", now=self.now
        )
        failed = self.repo.reserve_action(
            self.session["id"], "video", "BV5", "like", now=self.now
        )
        self.repo.update_action(success, "success", None, self.now)
        self.repo.update_action(unknown, "unknown", "timeout", self.now)
        self.repo.update_action(failed, "failed", "bad", self.now)
        self.assertEqual(self.repo.count_daily_action(self.plan_date, "like"), 4)
        self.assertTrue(self.repo.action_exists("video", "BV5", "like"))

    async def test_coin_reserve_is_enforced(self):
        self.client.coins = 10
        _, actions = self._service()
        result = await actions.maybe_execute(
            "coin", self.session["id"], self._video(),
            watched_seconds=60, watch_ratio=1.0,
        )
        self.assertIsNone(result)
        self.assertEqual(self.client.write_calls, [])
        self.assertEqual(self.repo.get_recent_actions(), [])

        self.client.coins = 11
        self.clock.now = self.now
        _, actions = self._service()
        result = await actions.maybe_execute(
            "coin", self.session["id"], self._video(),
            watched_seconds=60, watch_ratio=1.0,
        )
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["amount"], 1)
        self.assertIn(("pay_coin_video", ("BV6000000001", 1)), self.client.write_calls)
        self.assertEqual(self.repo.count_daily_action(self.plan_date, "coin"), 1)

    async def test_coin_can_use_two_when_quota_and_balance_allow(self):
        self.client.coins = 100
        _, actions = self._service()
        result = await actions.maybe_execute(
            "coin", self.session["id"], self._video(),
            watched_seconds=60, watch_ratio=1.0,
        )
        self.assertEqual(result["amount"], 2)
        self.assertIn(("pay_coin_video", ("BV6000000001", 2)), self.client.write_calls)
        self.assertEqual(self.repo.count_daily_action(self.plan_date, "coin"), 2)

    async def test_unknown_write_not_retried(self):
        self.client.write_errors["pay_coin_video"] = TimeoutError("timed out")
        _, actions = self._service()
        content = self._video()
        result = await actions.maybe_execute(
            "coin", self.session["id"], content,
            watched_seconds=60, watch_ratio=1.0,
        )
        self.assertEqual(result["status"], "unknown")
        actions_log = self.repo.get_recent_actions()
        self.assertEqual(actions_log[0]["status"], "unknown")
        result2 = await actions.maybe_execute(
            "coin", self.session["id"], content,
            watched_seconds=60, watch_ratio=1.0,
        )
        self.assertIsNone(result2)
        self.assertEqual(len(self.client.write_attempts), 1)
        self.assertEqual(len(self.client.write_calls), 0)

    async def test_auth_and_risk_errors_trip_breakers(self):
        self.client.write_errors["like_video"] = RuntimeError("-101 账号未登录")
        _, actions = self._service()
        with self.assertRaises(CircuitBroken) as raised:
            await actions.maybe_execute(
                "like", self.session["id"], self._video(),
                watched_seconds=60, watch_ratio=1.0,
            )
        self.assertEqual(raised.exception.breaker_type, "auth")
        self.assertEqual(self.repo.get_recent_actions()[0]["status"], "failed")
        self.assertTrue(
            any(row["breaker_type"] == "auth" for row in self.repo.active_breakers(self.now))
        )

        other_tmp = TemporaryDirectory()
        try:
            repo = BehaviorRepository(Path(other_tmp.name) / "behavior.db")
            now = self.now
            repo.create_plan(self.plan_date, {"like": 12, "coin": 3, "favorite": 3, "comment": 2, "repost": 1, "follow": 1}, now)
            session = repo.create_session(
                self.plan_date, now, now + timedelta(minutes=10), 600, 10, now,
                status="running",
            )
            client = FakeClient()
            client.write_errors["like_video"] = RuntimeError("HTTP 429 too many requests")
            clock = FakeClock(now)
            ctx = SessionApi(
                repo, self.plan_date, session["id"], clock=clock,
                sleep=clock.sleep, monotonic=clock.monotonic, min_interval=0,
            )
            actions = ActionService(
                repo, self.settings, client, ctx.request, self.profile,
                {"like": 12, "coin": 3, "favorite": 3, "comment": 2, "repost": 1, "follow": 1},
                session["id"], self.plan_date, FixedRng(0.0), clock,
            )
            with self.assertRaises(CircuitBroken) as risk:
                await actions.maybe_execute(
                    "like", session["id"], self._video(),
                    watched_seconds=60, watch_ratio=1.0,
                )
            self.assertEqual(risk.exception.breaker_type, "risk")
            breaker = [row for row in repo.active_breakers(now) if row["breaker_type"] == "risk"][0]
            self.assertEqual(breaker["resume_at"], "2026-12-20T00:00:00")
            repo.close()
        finally:
            other_tmp.cleanup()

    async def test_favorite_missing_folder_and_follow_checks(self):
        self.client.favorite_folders = {"list": []}
        _, actions = self._service()
        result = await actions.maybe_execute(
            "favorite", self.session["id"], self._video(),
            watched_seconds=60, watch_ratio=1.0,
        )
        self.assertIsNone(result)
        self.assertEqual(self.client.write_attempts, [])
        self.assertEqual(self.repo.get_recent_actions(), [])

        following_profile = make_profile(following_uids=["100"])
        _, actions = self._service(profile=following_profile)
        result = await actions.maybe_execute(
            "follow", self.session["id"], self._video("BV6000000002"),
            watched_seconds=60, watch_ratio=1.0,
        )
        self.assertIsNone(result)

        self.client.favorite_folders = {
            "list": [{"id": 9, "title": "默认收藏夹", "default": 1}]
        }
        _, actions = self._service()
        favorite = await actions.maybe_execute(
            "favorite", self.session["id"], self._video("BV6000000003"),
            watched_seconds=60, watch_ratio=1.0,
        )
        self.assertEqual(favorite["status"], "success")
        self.assertIn(
            ("set_video_favorite", ("BV6000000003", 9)),
            self.client.write_calls,
        )
        follow = await actions.maybe_execute(
            "follow", self.session["id"], self._video("BV6000000004"),
            watched_seconds=60, watch_ratio=1.0,
        )
        self.assertEqual(follow["status"], "success")
        self.assertIn(("follow_user", (100,)), self.client.write_calls)
        follow_log = [
            row for row in self.repo.get_recent_actions() if row["action"] == "follow"
        ][0]
        self.assertEqual(follow_log["target_type"], "user")
        self.assertEqual(follow_log["target_id"], "100")

    async def test_comment_categories_and_recent_dedup(self):
        _, actions = self._service()
        first = await actions.maybe_execute(
            "comment", self.session["id"], self._video("BV6000000010"),
            watched_seconds=60, watch_ratio=1.0,
        )
        second = await actions.maybe_execute(
            "comment", self.session["id"], self._video("BV6000000011"),
            watched_seconds=60, watch_ratio=1.0,
        )
        self.assertEqual(first["status"], "success")
        self.assertEqual(second["status"], "success")
        self.assertNotEqual(first["comment"], second["comment"])
        for result in (first, second):
            self.assertGreaterEqual(len(result["comment"]), 4)
            self.assertLessEqual(len(result["comment"]), 20)
        comments = [
            call for call in self.client.write_calls if call[0] == "comment_video"
        ]
        self.assertEqual(len(comments), 2)

    async def test_action_conditions_and_order(self):
        self.assertEqual(
            ACTION_ORDER,
            ("like", "coin", "favorite", "comment", "follow", "repost"),
        )
        _, actions = self._service()
        low = self._video("BV6000000020", match=0.3)
        for action in ("coin", "favorite", "comment", "follow", "repost"):
            self.assertIsNone(
                await actions.maybe_execute(
                    action, self.session["id"], low,
                    watched_seconds=60, watch_ratio=1.0,
                )
            )
        self.assertIsNone(
            await actions.maybe_execute(
                "coin", self.session["id"], self._video("BV6000000021"),
                watched_seconds=20, watch_ratio=0.4,
            )
        )
        self.assertIsNone(
            await actions.maybe_execute(
                "coin", self.session["id"], self._dynamic("7100"),
                watched_seconds=60, watch_ratio=1.0,
            )
        )
        self.assertEqual(self.client.write_attempts, [])
        repost = await actions.maybe_execute(
            "repost", self.session["id"], self._dynamic("7101"),
            watched_seconds=20, watch_ratio=1.0,
        )
        self.assertEqual(repost["status"], "success")
        self.assertIn(("repost_dynamic", ("7101", "转发动态")), self.client.write_calls)

    async def test_repost_ignores_match_but_skips_lottery(self):
        _, actions = self._service()
        lottery = self._dynamic("7102", match=1.0)
        lottery["title"] = "抽奖福利动态"
        self.assertIsNone(
            await actions.maybe_execute(
                "repost", self.session["id"], lottery,
                watched_seconds=20, watch_ratio=1.0,
            )
        )
        low_match = self._dynamic("7103", match=0.05)
        low_match["title"] = "普通编程分享"
        repost = await actions.maybe_execute(
            "repost", self.session["id"], low_match,
            watched_seconds=20, watch_ratio=1.0,
        )
        self.assertEqual(repost["status"], "success")
        self.assertIn(
            ("repost_dynamic", ("7103", "转发动态")), self.client.write_calls
        )

    def test_error_classification(self):
        self.assertEqual(classify_error(TimeoutError("timed out")), "unknown")
        self.assertEqual(classify_error(RuntimeError("HTTP 429")), "risk")
        self.assertEqual(classify_error(RuntimeError("-101 未登录")), "auth")
        self.assertEqual(classify_error(ValueError("bad request")), "general")


if __name__ == "__main__":
    unittest.main()
