import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from bilibili_api import Credential

from bilibili_lottery.notifier import (
    check_lottery_winning,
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
                "bilibili_lottery.notifier.load_notified_winnings",
                return_value=set(),
            ),
            patch("bilibili_lottery.notifier.add_notified_winning") as mock_add,
        ):
            results = await check_lottery_winning(self.cred)

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["id"], 1001)
        mock_add.assert_not_called()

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
                "fetch.importlib.import_module", return_value=config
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
                "fetch.importlib.import_module", return_value=config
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
                "fetch.importlib.import_module", return_value=config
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


if __name__ == "__main__":
    unittest.main()
