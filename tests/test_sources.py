import time
import unittest
from typing import cast
from unittest.mock import AsyncMock, patch

from bilibili_lottery.bili_client import BiliClient
from bilibili_lottery.sources import (
    extract_author_uid_from_dynamic_info,
    extract_dynamic_content,
    fetch_follow_lotteries,
    fetch_own_dynamics,
    fetch_up_dynamics,
    get_dynamic_author_uid,
    get_dynamic_content,
    get_dynamic_detail,
)


class FakeDynamic:
    def __init__(self, dyn_id):
        self.dyn_id = dyn_id

    def get_dynamic_id(self):
        return self.dyn_id


class FakeClient(BiliClient):
    def __init__(
        self,
        dynamics=None,
        opus_infos=None,
        details=None,
        follow_pages=None,
        user_pages=None,
    ):
        self.dynamics = dynamics or []
        self.opus_infos = opus_infos or {}
        self.details = details or {}
        self.follow_pages = list(follow_pages or [])
        self.user_pages = list(user_pages or [])
        self.calls = []

    async def get_user_dynamic_list(self, uid):
        self.calls.append(("user_list", uid))
        return self.dynamics

    async def get_opus_info(self, dynamic_obj):
        dyn_id = str(dynamic_obj.get_dynamic_id())
        self.calls.append(("opus", dyn_id))
        value = self.opus_infos[dyn_id]
        if isinstance(value, Exception):
            raise value
        return value

    async def get_follow_feed_page(self, offset=None):
        self.calls.append(("follow", offset))
        return self.follow_pages.pop(0)

    async def get_user_feed_page(self, uid, offset=None):
        self.calls.append(("user_page", uid, offset))
        return self.user_pages.pop(0)

    async def get_dynamic_info(self, dynamic_id):
        self.calls.append(("detail", dynamic_id))
        value = self.details[dynamic_id]
        if isinstance(value, Exception):
            raise value
        return value


def _opus_info(dyn_id, pub_ts):
    return {
        "item": {
            "id_str": str(dyn_id),
            "modules": [
                {
                    "module_type": "MODULE_TYPE_AUTHOR",
                    "module_author": {"pub_ts": pub_ts},
                }
            ],
        }
    }


def _feed_item(
    dyn_id,
    desc=None,
    opus=None,
    mid=100,
    name="UP",
    pub_ts=0,
    dyn_type=None,
    orig=None,
):
    module_dynamic = {}
    if desc is not None:
        module_dynamic["desc"] = {
            "rich_text_nodes": [{"text": desc}],
        }
    if opus is not None:
        module_dynamic["major"] = {
            "type": "MAJOR_TYPE_OPUS",
            "opus": {"summary": {"text": opus}},
        }
    item = {
        "id_str": str(dyn_id),
        "modules": {
            "module_author": {
                "mid": mid,
                "name": name,
                "pub_ts": pub_ts,
            },
            "module_dynamic": module_dynamic,
        },
    }
    if dyn_type is not None:
        item["type"] = dyn_type
    if orig is not None:
        item["orig"] = orig
    return item


class FetchUpDynamicsTests(unittest.IsolatedAsyncioTestCase):
    async def test_filters_and_saves_crawled_ids(self):
        now = int(time.time())
        info_map = {
            "1": _opus_info("1", now - 60),
            "2": _opus_info("2", now - 60),
            "3": _opus_info("3", now - 200 * 3600),
            "4": _opus_info("4", now - 60),
            "5": RuntimeError("detail failed"),
        }
        client = FakeClient(
            dynamics=[FakeDynamic(i) for i in ["1", "2", "3", "1", "4", "5"]],
            opus_infos=info_map,
        )
        with (
            patch(
                "bilibili_lottery.sources.load_crawled_ids",
                return_value=["old"],
            ),
            patch("bilibili_lottery.sources.save_crawled_ids") as mock_save,
            patch(
                "bilibili_lottery.sources.asyncio.sleep",
                new=AsyncMock(),
            ) as mock_sleep,
        ):
            result = await fetch_up_dynamics(
                999,
                client,
                limit=20,
                max_age_hours=168,
                skip_ids={"2"},
            )

        self.assertEqual(
            [info["item"]["id_str"] for info in result],
            ["1", "4"],
        )
        mock_save.assert_called_once_with(["old", "1", "4"])
        self.assertEqual(mock_sleep.await_count, 2)
        self.assertEqual(
            [call for call in client.calls if call[0] == "opus"],
            [("opus", "1"), ("opus", "3"), ("opus", "4"), ("opus", "5")],
        )

    async def test_uses_crawled_ids_when_skip_ids_not_given(self):
        now = int(time.time())
        client = FakeClient(
            dynamics=[FakeDynamic("1"), FakeDynamic("2")],
            opus_infos={
                "1": _opus_info("1", now - 60),
                "2": _opus_info("2", now - 60),
            },
        )
        with (
            patch(
                "bilibili_lottery.sources.load_crawled_ids",
                return_value=["1"],
            ),
            patch("bilibili_lottery.sources.save_crawled_ids") as mock_save,
            patch("bilibili_lottery.sources.asyncio.sleep", new=AsyncMock()),
        ):
            result = await fetch_up_dynamics(999, client)

        self.assertEqual([info["item"]["id_str"] for info in result], ["2"])
        mock_save.assert_called_once_with(["1", "2"])

    async def test_does_not_save_when_nothing_new(self):
        now = int(time.time())
        client = FakeClient(
            dynamics=[FakeDynamic("1")],
            opus_infos={"1": _opus_info("1", now - 60)},
        )
        with (
            patch(
                "bilibili_lottery.sources.load_crawled_ids",
                return_value=[],
            ),
            patch("bilibili_lottery.sources.save_crawled_ids") as mock_save,
            patch("bilibili_lottery.sources.asyncio.sleep", new=AsyncMock()),
        ):
            result = await fetch_up_dynamics(999, client, skip_ids={"1"})

        self.assertEqual(result, [])
        mock_save.assert_not_called()


class DynamicDetailExtractionTests(unittest.IsolatedAsyncioTestCase):
    def test_extract_dynamic_content_dict_modules(self):
        info = {
            "modules": {
                "module_dynamic": {
                    "desc": {
                        "rich_text_nodes": [
                            {"text": "关注"},
                            {"text": "并转发"},
                        ]
                    },
                    "major": {
                        "type": "MAJOR_TYPE_OPUS",
                        "opus": {"summary": {"text": "抽奖"}},
                    },
                }
            }
        }
        self.assertEqual(extract_dynamic_content(info), "关注并转发抽奖")

    def test_extract_dynamic_content_list_modules(self):
        info = {
            "item": {
                "modules": [
                    {
                        "module_type": "MODULE_TYPE_CONTENT",
                        "module_content": {
                            "paragraphs": [
                                {
                                    "text": {
                                        "nodes": [
                                            {
                                                "type": "TEXT_NODE_TYPE_WORD",
                                                "word": {"words": "评论"},
                                            },
                                            {
                                                "type": "TEXT_NODE_TYPE_WORD",
                                                "word": {"words": "抽奖"},
                                            },
                                        ]
                                    }
                                }
                            ]
                        },
                    }
                ]
            }
        }
        self.assertEqual(extract_dynamic_content(info), "评论抽奖")

    def test_extract_author_uid(self):
        self.assertEqual(
            extract_author_uid_from_dynamic_info(
                {"modules": {"module_author": {"mid": 123}}}
            ),
            123,
        )
        self.assertEqual(
            extract_author_uid_from_dynamic_info(
                {"modules": {"module_author": {"user": {"mid": 456}}}}
            ),
            456,
        )
        self.assertEqual(
            extract_author_uid_from_dynamic_info(
                {
                    "item": {
                        "modules": [
                            {
                                "module_type": "MODULE_TYPE_AUTHOR",
                                "module_author": {"mid": 789},
                            }
                        ]
                    }
                }
            ),
            789,
        )
        self.assertEqual(extract_author_uid_from_dynamic_info({}), 0)

    def test_non_dict_input(self):
        bad_info = cast(dict, None)
        self.assertEqual(extract_dynamic_content(bad_info), "")
        self.assertEqual(extract_author_uid_from_dynamic_info(bad_info), 0)

    async def test_detail_wrappers_use_client(self):
        info = {
            "modules": {
                "module_author": {"mid": 789},
                "module_dynamic": {
                    "desc": {
                        "rich_text_nodes": [{"text": "关注"}, {"text": "转发"}]
                    },
                    "major": {
                        "type": "MAJOR_TYPE_OPUS",
                        "opus": {"summary": {"text": "并抽奖"}},
                    },
                },
            }
        }
        client = FakeClient(details={"555": info})
        content = await get_dynamic_content("555", client)
        author_uid = await get_dynamic_author_uid("555", client)

        self.assertEqual(content, "关注转发并抽奖")
        self.assertEqual(author_uid, 789)
        self.assertEqual(client.calls, [("detail", "555"), ("detail", "555")])

    async def test_detail_single_request_returns_content_and_author(self):
        info = {
            "modules": {
                "module_author": {"mid": 789},
                "module_dynamic": {
                    "desc": {
                        "rich_text_nodes": [{"text": "关注并转发"}]
                    }
                },
            }
        }
        client = FakeClient(details={"555": info})

        content, author_uid = await get_dynamic_detail("555", client)

        self.assertEqual(content, "关注并转发")
        self.assertEqual(author_uid, 789)
        self.assertEqual(client.calls, [("detail", "555")])

    async def test_detail_wrapper_raises_on_bad_type(self):
        client = FakeClient(details={"555": ["unexpected"]})
        with self.assertRaises(ValueError):
            await get_dynamic_content("555", client)
        with self.assertRaises(ValueError):
            await get_dynamic_author_uid("555", client)
        with self.assertRaises(ValueError):
            await get_dynamic_detail("555", client)


class FetchFollowLotteriesTests(unittest.IsolatedAsyncioTestCase):
    async def test_paginates_and_filters_candidates(self):
        client = FakeClient(
            follow_pages=[
                {
                    "items": [
                        _feed_item("1", desc="关注转发抽奖", mid=10, name="UP1"),
                        _feed_item("2", desc="转发抽奖", mid=20, name="UP2"),
                        _feed_item("3", desc="今天天气不错", mid=30, name="UP3"),
                        _feed_item("4", opus="评论抽1位", mid=40, name="UP4"),
                        _feed_item("5", desc="抽奖", mid=50, name="UP5"),
                    ],
                    "has_more": True,
                    "offset": "OFF1",
                },
                {
                    "items": [
                        _feed_item("6", desc="转发抽奖", mid=60, name="UP6"),
                        _feed_item("7", desc="抽奖", mid=70, name="UP7"),
                    ],
                    "has_more": False,
                },
            ]
        )

        candidates = await fetch_follow_lotteries(
            client,
            limit=6,
            skip_ids={"5"},
            exclude_uids={20},
        )

        self.assertEqual(
            candidates,
            [
                {
                    "dyn_id": "1",
                    "author_uid": 10,
                    "content": "关注转发抽奖",
                    "author_name": "UP1",
                },
                {
                    "dyn_id": "4",
                    "author_uid": 40,
                    "content": "评论抽1位",
                    "author_name": "UP4",
                },
                {
                    "dyn_id": "6",
                    "author_uid": 60,
                    "content": "转发抽奖",
                    "author_name": "UP6",
                },
            ],
        )
        follow_calls = [c for c in client.calls if c[0] == "follow"]
        self.assertEqual(follow_calls, [("follow", None), ("follow", "OFF1")])

    async def test_stops_when_page_has_no_items(self):
        client = FakeClient(follow_pages=[{"items": [], "has_more": True}])
        candidates = await fetch_follow_lotteries(client, limit=200)
        self.assertEqual(candidates, [])
        self.assertEqual(client.calls, [("follow", None)])

    async def test_forward_uses_origin_dynamic_and_text(self):
        orig = _feed_item(
            "777",
            desc="互动抽奖 关注并转发",
            mid=200,
            name="抽奖原UP",
        )
        client = FakeClient(
            follow_pages=[
                {
                    "items": [
                        _feed_item(
                            "500",
                            desc="转发动态",
                            mid=100,
                            name="转发者",
                            dyn_type="DYNAMIC_TYPE_FORWARD",
                            orig=orig,
                        )
                    ],
                    "has_more": False,
                }
            ]
        )

        candidates = await fetch_follow_lotteries(client, limit=10)

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["dyn_id"], "777")
        self.assertEqual(candidates[0]["author_uid"], 200)
        self.assertEqual(candidates[0]["author_name"], "抽奖原UP")
        self.assertIn("互动抽奖", candidates[0]["content"])

    async def test_excludes_winning_announcements(self):
        client = FakeClient(
            follow_pages=[
                {
                    "items": [
                        _feed_item(
                            "8",
                            desc="恭喜@小明等10位同学中奖，已私信通知，详情请点击抽奖查看。",
                            mid=80,
                            name="UP8",
                        ),
                        _feed_item("9", desc="关注转发抽奖", mid=90, name="UP9"),
                    ],
                    "has_more": False,
                }
            ]
        )

        candidates = await fetch_follow_lotteries(client, limit=10)

        self.assertEqual([item["dyn_id"] for item in candidates], ["9"])


class FetchOwnDynamicsTests(unittest.IsolatedAsyncioTestCase):
    async def test_filters_by_age_and_paginates(self):
        now = int(time.time())
        old_ts = now - 40 * 86400
        recent_ts = now - 1 * 86400
        old_ts2 = now - 60 * 86400
        client = FakeClient(
            user_pages=[
                {
                    "items": [
                        _feed_item("11", desc="旧动态", pub_ts=old_ts),
                        _feed_item("12", desc="新动态", pub_ts=recent_ts),
                    ],
                    "has_more": True,
                    "offset": "NEXT",
                },
                {
                    "items": [
                        _feed_item("13", opus="旧图文抽奖", pub_ts=old_ts2),
                    ],
                    "has_more": False,
                },
            ]
        )

        old_dynamics = await fetch_own_dynamics(777, client, days=30)

        self.assertEqual(
            old_dynamics,
            [
                {
                    "dynamic_id": "11",
                    "timestamp": old_ts,
                    "content_summary": "旧动态",
                },
                {
                    "dynamic_id": "13",
                    "timestamp": old_ts2,
                    "content_summary": "旧图文抽奖",
                },
            ],
        )
        self.assertEqual(
            client.calls,
            [("user_page", 777, None), ("user_page", 777, "NEXT")],
        )

    async def test_stops_on_empty_page(self):
        client = FakeClient(user_pages=[{"items": [], "has_more": True}])
        old_dynamics = await fetch_own_dynamics(777, client, days=30)
        self.assertEqual(old_dynamics, [])
        self.assertEqual(client.calls, [("user_page", 777, None)])

    async def test_filters_forward_only_and_stops_at_limit(self):
        now = int(time.time())
        old_ts = now - 40 * 86400
        client = FakeClient(
            user_pages=[
                {
                    "items": [
                        _feed_item(
                            "21", desc="旧转发一", pub_ts=old_ts,
                            dyn_type="DYNAMIC_TYPE_FORWARD",
                        ),
                        _feed_item(
                            "22", desc="旧原创", pub_ts=old_ts,
                            dyn_type="DYNAMIC_TYPE_WORD",
                        ),
                        _feed_item(
                            "23", desc="旧转发二", pub_ts=old_ts,
                            dyn_type="DYNAMIC_TYPE_FORWARD",
                        ),
                        _feed_item(
                            "24", desc="旧转发三", pub_ts=old_ts,
                            dyn_type="DYNAMIC_TYPE_FORWARD",
                        ),
                    ],
                    "has_more": True,
                    "offset": "NEXT",
                }
            ]
        )

        old_dynamics = await fetch_own_dynamics(
            777, client, days=30, forwards_only=True, limit=2
        )

        self.assertEqual(
            [item["dynamic_id"] for item in old_dynamics],
            ["21", "23"],
        )
        self.assertEqual(client.calls, [("user_page", 777, None)])

    async def test_includes_origin_id_for_duplicate_cleanup(self):
        client = FakeClient(
            user_pages=[
                {
                    "items": [
                        _feed_item(
                            "41", desc="转发", pub_ts=100,
                            dyn_type="DYNAMIC_TYPE_FORWARD",
                            orig={"id_str": "900"},
                        ),
                        _feed_item(
                            "42", desc="普通动态", pub_ts=100,
                            dyn_type="DYNAMIC_TYPE_WORD",
                        ),
                    ],
                    "has_more": False,
                }
            ]
        )

        old_dynamics = await fetch_own_dynamics(
            777, client, days=None, forwards_only=True, include_origin=True
        )

        self.assertEqual(len(old_dynamics), 1)
        self.assertEqual(old_dynamics[0]["dynamic_id"], "41")
        self.assertEqual(old_dynamics[0]["origin_id"], "900")

    async def test_skips_excluded_ids(self):
        now = int(time.time())
        old_ts = now - 40 * 86400
        client = FakeClient(
            user_pages=[
                {
                    "items": [
                        _feed_item(
                            "31", desc="已删除", pub_ts=old_ts,
                            dyn_type="DYNAMIC_TYPE_FORWARD",
                        ),
                        _feed_item(
                            "32", desc="旧转发", pub_ts=old_ts,
                            dyn_type="DYNAMIC_TYPE_FORWARD",
                        ),
                    ],
                    "has_more": False,
                }
            ]
        )

        old_dynamics = await fetch_own_dynamics(
            777, client, days=30, forwards_only=True,
            limit=2, exclude_ids={"31"},
        )

        self.assertEqual(
            [item["dynamic_id"] for item in old_dynamics],
            ["32"],
        )


if __name__ == "__main__":
    unittest.main()
