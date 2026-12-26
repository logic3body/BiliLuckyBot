import json
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from bilibili_api import Credential

from bilibili_lottery.notifier import (
    check_lottery_winning,
    classify_winning_content,
    mark_notified_winnings,
)
import fetch


class NotifierTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cred = Credential(
            sessdata="sess",
            bili_jct="jct",
            buvid3="b3",
            buvid4="b4",
        )
        self.results = [
            {
                "id": "1001",
                "source": "UP",
                "content": "恭喜中奖",
                "url": "https://example.com/1",
                "time": "2026-01-01 00:00:00",
                "keyword": "中奖",
            }
        ]

    async def test_check_winning_does_not_mark_before_delivery(self):
        notifications = {
            "items": [
                {
                    "id": 1001,
                    "item": {
                        "source_content": "恭喜中奖",
                        "uri": "https://example.com/1",
                    },
                    "user": {"nickname": "UP"},
                    "at_time": 1767225600,
                }
            ]
        }
        with (
            patch(
                "bilibili_lottery.notifier.BiliClient.get_at_notifications",
                new=AsyncMock(return_value=notifications),
            ),
            patch(
                "bilibili_lottery.notifier.BiliClient.get_private_sessions",
                new=AsyncMock(return_value={"session_list": []}),
            ),
            patch(
                "bilibili_lottery.notifier.load_notified_winnings",
                return_value=set(),
            ),
            patch("bilibili_lottery.notifier.add_notified_winning") as mock_add,
        ):
            results = await check_lottery_winning(self.cred)

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["id"], 1001)
        mock_add.assert_not_called()

    async def test_check_winning_propagates_api_error(self):
        with patch(
            "bilibili_lottery.notifier.BiliClient.get_at_notifications",
            new=AsyncMock(side_effect=RuntimeError("boom")),
        ):
            with self.assertRaises(RuntimeError):
                await check_lottery_winning(self.cred)

    async def test_mark_notified_winnings(self):
        with patch(
            "bilibili_lottery.notifier.add_notified_winning"
        ) as mock_add:
            mark_notified_winnings(
                [{"id": "1001"}, {"id": None}, {"id": "1002"}]
            )

        self.assertEqual(
            [call.args[0] for call in mock_add.call_args_list],
            ["1001", "1002"],
        )

    async def test_check_lottery_marks_only_after_push_success(self):
        config = SimpleNamespace(SERVERCHAN_SCKEY="test-key")
        with (
            patch(
                "fetch.load_config", return_value=config
            ),
            patch(
                "fetch.ensure_credential",
                new=AsyncMock(return_value=self.cred),
            ),
            patch(
                "fetch.check_lottery_winning",
                new=AsyncMock(return_value=self.results),
            ),
            patch("fetch.print_winning_notifications"),
            patch("fetch.log_winning"),
            patch("fetch.serverchan_push", return_value=True) as mock_push,
            patch("fetch.mark_notified_winnings") as mock_mark,
        ):
            await fetch.cmd_check_lottery()

        mock_push.assert_called_once()
        mock_mark.assert_called_once_with(self.results)

    async def test_check_lottery_does_not_mark_when_push_fails(self):
        config = SimpleNamespace(SERVERCHAN_SCKEY="test-key")
        with (
            patch(
                "fetch.load_config", return_value=config
            ),
            patch(
                "fetch.ensure_credential",
                new=AsyncMock(return_value=self.cred),
            ),
            patch(
                "fetch.check_lottery_winning",
                new=AsyncMock(return_value=self.results),
            ),
            patch("fetch.print_winning_notifications"),
            patch("fetch.log_winning"),
            patch("fetch.serverchan_push", return_value=False),
            patch("fetch.mark_notified_winnings") as mock_mark,
        ):
            await fetch.cmd_check_lottery()

        mock_mark.assert_not_called()

    async def test_check_lottery_marks_without_push_channel(self):
        config = SimpleNamespace(SERVERCHAN_SCKEY="")
        with (
            patch(
                "fetch.load_config", return_value=config
            ),
            patch(
                "fetch.ensure_credential",
                new=AsyncMock(return_value=self.cred),
            ),
            patch(
                "fetch.check_lottery_winning",
                new=AsyncMock(return_value=self.results),
            ),
            patch("fetch.print_winning_notifications"),
            patch("fetch.log_winning"),
            patch("fetch.serverchan_push") as mock_push,
            patch("fetch.mark_notified_winnings") as mock_mark,
        ):
            await fetch.cmd_check_lottery()

        mock_push.assert_not_called()
        mock_mark.assert_called_once_with(self.results)


class PrivateMessageWinningTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cred = Credential(
            sessdata="sess",
            bili_jct="jct",
            buvid3="b3",
            buvid4="b4",
        )

    async def test_detects_winning_private_message(self):
        now = int(time.time())
        sessions = {
            "session_list": [
                {
                    "talker_id": 888,
                    "session_type": 1,
                    "session_ts": now * 1_000_000,
                    "last_msg": {"timestamp": now, "msg_type": 1},
                }
            ]
        }
        messages = {
            "messages": [
                {
                    "sender_uid": 888,
                    "msg_type": 1,
                    "msg_key": 12345,
                    "timestamp": now,
                    "content": json.dumps(
                        {"content": "恭喜你中奖，请私信收货地址"},
                        ensure_ascii=False,
                    ),
                }
            ]
        }
        with (
            patch(
                "bilibili_lottery.notifier.BiliClient.get_at_notifications",
                new=AsyncMock(return_value={"items": []}),
            ),
            patch(
                "bilibili_lottery.notifier.BiliClient.get_private_sessions",
                new=AsyncMock(return_value=sessions),
            ),
            patch(
                "bilibili_lottery.notifier.BiliClient.get_private_messages",
                new=AsyncMock(return_value=messages),
            ),
            patch(
                "bilibili_lottery.notifier.load_notified_winnings",
                return_value=set(),
            ),
            patch("bilibili_lottery.notifier.asyncio.sleep", new=AsyncMock()),
        ):
            results = await check_lottery_winning(self.cred)

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["id"], "dm:12345")
        self.assertIn("中奖", results[0]["keyword"])
        self.assertIn("UID 888", results[0]["source"])

    async def test_ignores_promotional_private_message(self):
        now = int(time.time())
        sessions = {
            "session_list": [
                {
                    "talker_id": 888,
                    "session_type": 1,
                    "last_msg": {"timestamp": now},
                }
            ]
        }
        ad_text = (
            "恭喜抽中策略玩家专属礼\n"
            "年度策略新作火爆公测中！立即前往下载>>https://b23.tv/abc "
            "每日登录领取福利"
        )
        messages = {
            "messages": [
                {
                    "sender_uid": 888,
                    "msg_key": 3,
                    "timestamp": now,
                    "content": json.dumps({"content": ad_text}, ensure_ascii=False),
                }
            ]
        }
        with (
            patch(
                "bilibili_lottery.notifier.BiliClient.get_at_notifications",
                new=AsyncMock(return_value={"items": []}),
            ),
            patch(
                "bilibili_lottery.notifier.BiliClient.get_private_sessions",
                new=AsyncMock(return_value=sessions),
            ),
            patch(
                "bilibili_lottery.notifier.BiliClient.get_private_messages",
                new=AsyncMock(return_value=messages),
            ),
            patch(
                "bilibili_lottery.notifier.load_notified_winnings",
                return_value=set(),
            ),
            patch("bilibili_lottery.notifier.asyncio.sleep", new=AsyncMock()),
        ):
            results = await check_lottery_winning(self.cred)

        self.assertEqual(results, [])

    async def test_ignores_own_and_negative_private_messages(self):
        now = int(time.time())
        sessions = {
            "session_list": [
                {
                    "talker_id": 888,
                    "session_type": 1,
                    "last_msg": {"timestamp": now},
                }
            ]
        }
        messages = {
            "messages": [
                {
                    "sender_uid": 888,
                    "msg_key": 1,
                    "timestamp": now,
                    "content": json.dumps({"content": "很遗憾，你未中奖"}, ensure_ascii=False),
                },
                {
                    "sender_uid": 1,
                    "msg_key": 2,
                    "timestamp": now,
                    "content": json.dumps({"content": "我中奖了"}, ensure_ascii=False),
                },
            ]
        }
        with (
            patch(
                "bilibili_lottery.notifier.BiliClient.get_at_notifications",
                new=AsyncMock(return_value={"items": []}),
            ),
            patch(
                "bilibili_lottery.notifier.BiliClient.get_private_sessions",
                new=AsyncMock(return_value=sessions),
            ),
            patch(
                "bilibili_lottery.notifier.BiliClient.get_private_messages",
                new=AsyncMock(return_value=messages),
            ),
            patch(
                "bilibili_lottery.notifier.load_notified_winnings",
                return_value=set(),
            ),
            patch("bilibili_lottery.notifier.asyncio.sleep", new=AsyncMock()),
        ):
            results = await check_lottery_winning(self.cred)

        self.assertEqual(results, [])


class WinningClassifierTests(unittest.TestCase):
    def test_strong_keyword_matches(self):
        keyword, confidence = classify_winning_content("恭喜你中奖了，请私信地址")
        self.assertEqual(keyword, "中奖")
        self.assertEqual(confidence, "high")

    def test_weak_keyword_requires_lottery_context(self):
        self.assertEqual(classify_winning_content("恭喜你通过了考试"), (None, ""))
        keyword, confidence = classify_winning_content("恭喜！抽奖结果已公布")
        self.assertEqual(keyword, "恭喜")
        self.assertEqual(confidence, "medium")

    def test_negative_phrase_excludes_notification(self):
        self.assertEqual(
            classify_winning_content("很遗憾，你未中奖，下次加油"),
            (None, ""),
        )

    def test_custom_keywords_override_defaults(self):
        keyword, confidence = classify_winning_content(
            "你的作品已入选优秀名单",
            keywords=["入选", "获选"],
        )
        self.assertEqual(keyword, "入选")
        self.assertEqual(confidence, "high")


class WinningNotificationFilterTests(unittest.IsolatedAsyncioTestCase):
    async def test_filters_false_positives_and_keeps_real_winning(self):
        notifications = {
            "items": [
                {
                    "id": 2001,
                    "item": {
                        "source_content": "恭喜你通过了考试",
                        "uri": "https://example.com/1",
                    },
                    "user": {"nickname": "某UP"},
                    "at_time": 1767225600,
                },
                {
                    "id": 2002,
                    "item": {
                        "source_content": "恭喜中奖，请私信收货地址",
                        "uri": "https://example.com/2",
                    },
                    "user": {"nickname": "抽奖UP"},
                    "at_time": 1767225600,
                },
            ]
        }
        cred = Credential(
            sessdata="sess",
            bili_jct="jct",
            buvid3="b3",
            buvid4="b4",
        )
        with (
            patch(
                "bilibili_lottery.notifier.BiliClient.get_at_notifications",
                new=AsyncMock(return_value=notifications),
            ),
            patch(
                "bilibili_lottery.notifier.BiliClient.get_private_sessions",
                new=AsyncMock(return_value={"session_list": []}),
            ),
            patch(
                "bilibili_lottery.notifier.load_notified_winnings",
                return_value=set(),
            ),
        ):
            results = await check_lottery_winning(cred)

        self.assertEqual([item["id"] for item in results], [2002])
        self.assertEqual(results[0]["confidence"], "high")


if __name__ == "__main__":
    unittest.main()
