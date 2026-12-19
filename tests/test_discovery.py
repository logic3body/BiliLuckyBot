import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from bilibili_lottery.bili_client import BiliClient
from bilibili_lottery.discovery import (
    discover_from_follow_feed,
    discover_from_user_search,
    inspect_roundup_item,
)
from bilibili_lottery.state import StateStore


class FakeClient(BiliClient):
    def __init__(self, follow_pages=None, search_results=None):
        self.follow_pages = list(follow_pages or [])
        self.search_results = dict(search_results or {})
        self.calls = []

    async def get_follow_feed_page(self, offset=None):
        self.calls.append(("follow", offset))
        return self.follow_pages.pop(0)

    async def search_users(self, keyword, page=1, page_size=20):
        self.calls.append(("search", keyword, page, page_size))
        return self.search_results.get((keyword, page), {"result": []})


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


def _feed_item(dyn_id, uid, name, nodes):
    return {
        "id_str": str(dyn_id),
        "modules": {
            "module_author": {"mid": uid, "name": name},
            "module_dynamic": {
                "desc": {"rich_text_nodes": nodes}
            },
        },
    }


class InspectRoundupItemTests(unittest.TestCase):
    def test_multiple_links_without_category_is_flat(self):
        item = _feed_item(
            "1",
            100,
            "汇总号",
            [
                _link_node("抽奖一", "https://t.bilibili.com/101"),
                _link_node("抽奖二", "https://t.bilibili.com/102"),
            ],
        )
        matched, flat, sample_url = inspect_roundup_item(item)
        self.assertTrue(matched)
        self.assertTrue(flat)
        self.assertEqual(sample_url, "https://t.bilibili.com/101")

    def test_multiple_links_with_category_is_not_flat(self):
        item = _feed_item(
            "2",
            100,
            "汇总号",
            [
                _text_node("转发抽奖"),
                _link_node("抽奖一", "https://t.bilibili.com/101"),
                _link_node("抽奖二", "https://t.bilibili.com/102"),
            ],
        )
        matched, flat, _ = inspect_roundup_item(item)
        self.assertTrue(matched)
        self.assertFalse(flat)

    def test_single_link_is_ignored(self):
        item = _feed_item(
            "3",
            100,
            "普通用户",
            [_link_node("抽奖", "https://t.bilibili.com/101")],
        )
        matched, _, _ = inspect_roundup_item(item)
        self.assertFalse(matched)


class DiscoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "state.db"
        self.store = StateStore(self.db_path)

    def tearDown(self):
        self.store.close()
        self.tmpdir.cleanup()

    async def test_follow_feed_discovers_sources_and_dedupes_events(self):
        nodes = [
            _link_node("抽奖一", "https://t.bilibili.com/101"),
            _link_node("抽奖二", "https://t.bilibili.com/102"),
        ]
        page = {
            "items": [
                _feed_item("11", 500, "汇总A", nodes),
                _feed_item("12", 500, "汇总A", nodes),
                _feed_item("13", 999, "已排除", nodes),
                _feed_item(
                    "14",
                    501,
                    "普通人",
                    [_link_node("抽奖", "https://t.bilibili.com/103")],
                ),
            ],
            "has_more": False,
        }

        client = FakeClient(follow_pages=[page])
        summary = await discover_from_follow_feed(
            client,
            self.store,
            limit=10,
            exclude_uids={999},
        )

        self.assertEqual(summary.scanned_follow, 4)
        self.assertEqual(summary.follow_hits, 2)
        self.assertEqual(summary.new_records, 2)
        rows = self.store.list_discovered_sources()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["uid"], "500")
        self.assertEqual(rows[0]["name"], "汇总A")
        self.assertEqual(rows[0]["hit_count"], 2)
        self.assertTrue(rows[0]["flat"])
        self.assertEqual(rows[0]["status"], "candidate")

        client2 = FakeClient(follow_pages=[page])
        summary2 = await discover_from_follow_feed(
            client2,
            self.store,
            limit=10,
            exclude_uids={999},
        )
        self.assertEqual(summary2.new_records, 0)
        self.assertEqual(
            self.store.list_discovered_sources()[0]["hit_count"],
            2,
        )

    async def test_user_search_records_candidates_and_dedupes(self):
        client = FakeClient(
            search_results={
                ("抽奖汇总", 1): {
                    "result": [
                        {"mid": 601, "uname": "用户甲"},
                        {"mid": 602, "uname": "用户乙"},
                    ]
                },
            }
        )

        with patch(
            "bilibili_lottery.discovery.asyncio.sleep",
            new=AsyncMock(),
        ):
            summary = await discover_from_user_search(
                client,
                self.store,
                keywords=["抽奖汇总", "互动抽奖"],
                pages=1,
                page_size=20,
                exclude_uids={602},
            )

        self.assertEqual(summary.scanned_search, 1)
        self.assertEqual(summary.new_records, 1)
        rows = self.store.list_discovered_sources()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["uid"], "601")
        self.assertEqual(rows[0]["source"], "search:抽奖汇总")
        self.assertEqual(
            rows[0]["sample_url"],
            "https://space.bilibili.com/601",
        )

        with patch(
            "bilibili_lottery.discovery.asyncio.sleep",
            new=AsyncMock(),
        ):
            summary2 = await discover_from_user_search(
                client,
                self.store,
                keywords=["抽奖汇总"],
                pages=1,
                page_size=20,
                exclude_uids={602},
            )
        self.assertEqual(summary2.new_records, 0)
        self.assertEqual(
            self.store.list_discovered_sources()[0]["hit_count"],
            1,
        )


if __name__ == "__main__":
    unittest.main()
