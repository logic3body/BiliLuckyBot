import io
import time
import unittest
from contextlib import redirect_stdout
from unittest.mock import AsyncMock, patch

from bilibili_lottery.bili_client import BiliClient
from bilibili_lottery.sources import FollowFeedSource, TargetAccountSource


class FakeClient(BiliClient):
    def __init__(self, user_pages=None, follow_pages=None, article_links=None):
        self.user_pages = list(user_pages or [])
        self.follow_pages = list(follow_pages or [])
        self.article_links = dict(article_links or {})
        self.calls = []

    async def get_user_feed_page(self, uid, offset=None):
        self.calls.append(("user_page", uid, offset))
        return self.user_pages.pop(0)

    async def get_follow_feed_page(self, offset=None):
        self.calls.append(("follow", offset))
        return self.follow_pages.pop(0)

    async def get_opus_page_links(self, dynamic_id):
        self.calls.append(("opus_page", dynamic_id))
        return list(self.article_links.get(str(dynamic_id), []))


def _feed_dynamic(dyn_id, pub_ts, mid=200, name="汇总号", nodes=None):
    return {
        "id_str": str(dyn_id),
        "modules": {
            "module_author": {
                "mid": mid,
                "name": name,
                "pub_ts": pub_ts,
            },
            "module_dynamic": {
                "desc": {"rich_text_nodes": nodes or []}
            },
        },
    }


def _link_node(text, url):
    return {
        "type": "TEXT_NODE_TYPE_WORD",
        "word": {"words": text},
        "jump_url": url,
    }


def _text_node(text):
    return {
        "type": "TEXT_NODE_TYPE_WORD",
        "word": {"words": text},
    }


def _feed_item(dyn_id, mid=300, name="UP", text="转发抽奖 关注并转发"):
    return {
        "id_str": str(dyn_id),
        "modules": {
            "module_author": {"mid": mid, "name": name},
            "module_dynamic": {
                "desc": {
                    "rich_text_nodes": [
                        {"type": "TEXT_NODE_TYPE_WORD", "word": {"words": text}}
                    ]
                }
            },
        },
    }


class TargetAccountSourceTests(unittest.IsolatedAsyncioTestCase):
    async def test_feed_page_flat_mode_processes_all_posts_and_skips_ids(self):
        now = int(time.time())
        nodes = [
            _link_node("抽奖一", "//t.bilibili.com/101?from=feed"),
            _link_node("抽奖一重复", "https://t.bilibili.com/101"),
            _link_node("抽奖二", "https://www.bilibili.com/opus/102"),
        ]
        client = FakeClient(
            user_pages=[
                {
                    "items": [
                        _feed_dynamic("2", now - 60, nodes=nodes),
                        _feed_dynamic(
                            "1",
                            now - 60,
                            nodes=[_link_node("其他", "https://t.bilibili.com/103")],
                        ),
                    ],
                    "has_more": False,
                }
            ]
        )

        result = await TargetAccountSource(999, flat=True).fetch(
            client,
            skip_ids={"102"},
        )

        self.assertEqual(
            [(c.dyn_id, c.origin_dyn_id) for c in result.candidates],
            [("101", "2"), ("103", "1")],
        )
        self.assertEqual(result.candidates[0].kind, "forward")
        self.assertEqual(len(result.raw_dynamics), 2)
        self.assertEqual(result.next_cursor, "2")
        self.assertEqual(client.calls, [("user_page", 999, None)])

    async def test_flat_article_fetches_body_links_and_filters_internal(self):
        now = int(time.time())
        article = _feed_dynamic("9000", now - 60)
        article["type"] = "DYNAMIC_TYPE_ARTICLE"
        client = FakeClient(
            user_pages=[
                {
                    "items": [article],
                    "has_more": False,
                }
            ],
            article_links={
                "9000": [
                    {"name": "抽奖一", "url": "https://t.bilibili.com/101?from=page"},
                    {"name": "抽奖二", "url": "https://www.bilibili.com/opus/102"},
                    {"name": "【官方抽奖合集】开奖部分", "url": "https://www.bilibili.com/opus/103"},
                    {"name": "本篇充电专栏", "url": "https://www.bilibili.com/opus/104"},
                ]
            },
        )

        with patch("bilibili_lottery.sources.asyncio.sleep", new=AsyncMock()):
            result = await TargetAccountSource(999, flat=True).fetch(client)

        self.assertEqual(
            [(c.dyn_id, c.url, c.origin_dyn_id) for c in result.candidates],
            [
                ("101", "https://t.bilibili.com/101", "9000"),
                ("102", "https://www.bilibili.com/opus/102", "9000"),
            ],
        )
        self.assertIn(("opus_page", "9000"), client.calls)

    async def test_flat_processes_post_without_links_and_later_posts(self):
        now = int(time.time())
        client = FakeClient(
            user_pages=[
                {
                    "items": [
                        _feed_dynamic("4", now - 60),
                        _feed_dynamic("3", now - 60),
                        _feed_dynamic(
                            "2",
                            now - 60,
                            nodes=[
                                _link_node(
                                    "抽奖一", "https://t.bilibili.com/101"
                                )
                            ],
                        ),
                        _feed_dynamic(
                            "1",
                            now - 60,
                            nodes=[
                                _link_node(
                                    "抽奖二", "https://t.bilibili.com/102"
                                )
                            ],
                        ),
                    ],
                    "has_more": False,
                }
            ]
        )

        result = await TargetAccountSource(999, flat=True).fetch(client)

        self.assertEqual(
            [(c.dyn_id, c.origin_dyn_id) for c in result.candidates],
            [("101", "2"), ("102", "1")],
        )
        self.assertEqual(len(result.raw_dynamics), 4)

    async def test_store_records_fetched_posts_and_skips_processed(self):
        from pathlib import Path
        import tempfile
        from bilibili_lottery.state import StateStore

        now = int(time.time())
        article = _feed_dynamic("9000", now - 60)
        article["type"] = "DYNAMIC_TYPE_ARTICLE"
        client = FakeClient(
            user_pages=[
                {"items": [article], "has_more": False},
                {"items": [article], "has_more": False},
            ],
            article_links={
                "9000": [{"name": "抽奖一", "url": "https://t.bilibili.com/101"}]
            },
        )
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "state.db")
            try:
                with patch(
                    "bilibili_lottery.sources.asyncio.sleep",
                    new=AsyncMock(),
                ):
                    first = await TargetAccountSource(999, flat=True).fetch(
                        client,
                        store=store,
                    )
                self.assertEqual([c.dyn_id for c in first.candidates], ["101"])
                self.assertEqual(
                    store.record_source_dynamics(999, ["9000"]),
                    0,
                )
                self.assertEqual(
                    store.processed_source_dynamic_ids(999),
                    set(),
                )

                store.mark_source_dynamics_processed(["9000"])
                self.assertIn(
                    "9000",
                    store.processed_source_dynamic_ids(999),
                )

                # 已处理过的来源动态不再重复抓取正文链接
                with patch(
                    "bilibili_lottery.sources.asyncio.sleep",
                    new=AsyncMock(),
                ):
                    second = await TargetAccountSource(999, flat=True).fetch(
                        client,
                        store=store,
                    )
                self.assertEqual(second.candidates, [])
                self.assertEqual(
                    [c for c in client.calls if c[0] == "opus_page"],
                    [("opus_page", "9000")],
                )
            finally:
                store.close()

    async def test_forward_source_uses_origin_dynamic_as_candidate(self):
        now = int(time.time())
        item = _feed_dynamic("500", now - 60)
        item["type"] = "DYNAMIC_TYPE_FORWARD"
        item["orig"] = {
            "id_str": "777",
            "modules": {
                "module_author": {"mid": 888, "name": "原UP"},
                "module_dynamic": {
                    "desc": {
                        "rich_text_nodes": [
                            {"type": "TEXT_NODE_TYPE_WORD",
                             "word": {"words": "互动抽奖"}}
                        ]
                    }
                },
            },
        }
        client = FakeClient(
            user_pages=[{"items": [item], "has_more": False}]
        )

        result = await TargetAccountSource(500).fetch(client)

        self.assertEqual(
            [(c.kind, c.dyn_id, c.url) for c in result.candidates],
            [("forward", "777", "https://t.bilibili.com/777")],
        )

    async def test_classified_mode_warns_on_unmatched_links(self):
        now = int(time.time())
        nodes = [
            _link_node("未分类", "https://t.bilibili.com/999"),
            _text_node("转发抽奖"),
            _link_node("转发一", "https://t.bilibili.com/101"),
            _text_node("互动抽奖"),
            _link_node("互动一", "https://t.bilibili.com/102"),
        ]
        client = FakeClient(
            user_pages=[
                {
                    "items": [_feed_dynamic("1", now - 60, nodes=nodes)],
                    "has_more": False,
                }
            ]
        )
        output = io.StringIO()

        with redirect_stdout(output):
            result = await TargetAccountSource(999).fetch(client)

        self.assertEqual(
            [(c.kind, c.dyn_id) for c in result.candidates],
            [("forward", "101"), ("interact", "102")],
        )
        self.assertTrue(all(c.author_uid == 200 for c in result.candidates))
        self.assertIn("1 个动态链接未匹配到抽奖分类", output.getvalue())
        self.assertIn("999", output.getvalue())

    async def test_cursor_stops_at_previous_newest_id(self):
        now = int(time.time())
        client = FakeClient(
            user_pages=[
                {
                    "items": [
                        _feed_dynamic("105", now - 60),
                        _feed_dynamic("104", now - 60),
                        _feed_dynamic("103", now - 60),
                    ],
                    "has_more": True,
                    "offset": "OFF1",
                },
                {
                    "items": [_feed_dynamic("102", now - 60)],
                    "has_more": False,
                },
            ]
        )

        result = await TargetAccountSource(999).fetch(client, cursor="103")

        self.assertEqual(
            [item["id_str"] for item in result.raw_dynamics],
            ["105", "104"],
        )
        self.assertEqual(result.next_cursor, "105")
        self.assertEqual(client.calls, [("user_page", 999, None)])

    async def test_cursor_with_more_items_than_page_limit_fetches_all(self):
        now = int(time.time())
        client = FakeClient(
            user_pages=[
                {
                    "items": [
                        _feed_dynamic("105", now - 60),
                        _feed_dynamic("104", now - 60),
                        _feed_dynamic("103", now - 60),
                    ],
                    "has_more": True,
                    "offset": "OFF1",
                },
                {
                    "items": [
                        _feed_dynamic("102", now - 60),
                        _feed_dynamic("101", now - 60),
                        _feed_dynamic("100", now - 60),
                    ],
                    "has_more": False,
                },
            ]
        )

        with patch("bilibili_lottery.sources.asyncio.sleep", new=AsyncMock()):
            result = await TargetAccountSource(999).fetch(
                client,
                limit=2,
                cursor="100",
            )

        self.assertEqual(
            [item["id_str"] for item in result.raw_dynamics],
            ["105", "104", "103", "102", "101"],
        )
        self.assertEqual(result.next_cursor, "105")
        self.assertEqual(
            client.calls,
            [("user_page", 999, None), ("user_page", 999, "OFF1")],
        )

    async def test_article_without_parsed_links_marks_source_failed(self):
        now = int(time.time())
        article = _feed_dynamic("9000", now - 60)
        article["type"] = "DYNAMIC_TYPE_ARTICLE"
        client = FakeClient(
            user_pages=[{"items": [article], "has_more": False}],
            article_links={"9000": []},
        )

        with patch("bilibili_lottery.sources.asyncio.sleep", new=AsyncMock()):
            result = await TargetAccountSource(999, flat=True).fetch(client)

        self.assertEqual(result.candidates, [])
        self.assertEqual(result.failed_source_ids, ["9000"])

    async def test_follows_offset_until_limit(self):
        now = int(time.time())
        client = FakeClient(
            user_pages=[
                {
                    "items": [
                        _feed_dynamic("105", now - 60),
                        _feed_dynamic("104", now - 60),
                    ],
                    "has_more": True,
                    "offset": "OFF1",
                },
                {
                    "items": [
                        _feed_dynamic("103", now - 60),
                        _feed_dynamic("102", now - 60),
                    ],
                    "has_more": False,
                },
            ]
        )

        with patch("bilibili_lottery.sources.asyncio.sleep", new=AsyncMock()):
            result = await TargetAccountSource(999).fetch(client, limit=4)

        self.assertEqual(
            [item["id_str"] for item in result.raw_dynamics],
            ["105", "104", "103", "102"],
        )
        self.assertEqual(
            client.calls,
            [("user_page", 999, None), ("user_page", 999, "OFF1")],
        )


class FollowFeedSourceTests(unittest.IsolatedAsyncioTestCase):
    async def test_returns_unified_candidates_and_filters(self):
        client = FakeClient(
            follow_pages=[
                {
                    "items": [
                        _feed_item("55", mid=300, name="UP"),
                        _feed_item("66", mid=999, name="汇总号"),
                        _feed_item("77", mid=301, name="已参与"),
                        _feed_item("88", mid=0, name="无作者"),
                        _feed_item(
                            "99",
                            mid=302,
                            name="普通用户",
                            text="今天的普通动态",
                        ),
                    ],
                    "has_more": False,
                }
            ]
        )

        result = await FollowFeedSource().fetch(
            client,
            skip_ids={"77"},
            exclude_uids={999},
        )

        self.assertEqual(len(result.candidates), 1)
        candidate = result.candidates[0]
        self.assertEqual(candidate.dyn_id, "55")
        self.assertEqual(candidate.kind, "forward")
        self.assertEqual(candidate.author_uid, 300)
        self.assertEqual(candidate.author_name, "UP")
        self.assertEqual(candidate.url, "https://t.bilibili.com/55")
        self.assertEqual(candidate.origin_dyn_id, "55")
        self.assertIn("关注并转发", candidate.content)


if __name__ == "__main__":
    unittest.main()
