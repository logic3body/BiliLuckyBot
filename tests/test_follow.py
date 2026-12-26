import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import AsyncMock, Mock, patch

from bilibili_lottery.follow import cmd_follow
from bilibili_lottery.sources import LotteryCandidate, SourceFetchResult


class FollowSkipTests(unittest.IsolatedAsyncioTestCase):
    async def test_unparseable_candidate_is_skipped_not_failed(self):
        candidate = LotteryCandidate(
            dyn_id="123456",
            kind="forward",
            author_uid=42,
            author_name="测试账号",
            content="游戏例行停机维护公告",
            url="https://t.bilibili.com/123456",
        )
        store = Mock()
        store.skip_ids.return_value = set()
        store.should_process.return_value = True

        source = Mock()
        source.fetch = AsyncMock(
            return_value=SourceFetchResult(candidates=[candidate])
        )
        client = Mock()
        client.get_self_info = AsyncMock(return_value={"mid": 99})
        config = Mock(
            TARGET_UID=1,
            TARGET_UIDS=[7],
            FLAT_FORWARD_UIDS=[8],
            EXCLUDE_UIDS=[9],
            FOLLOW_SCAN_LIMIT=50,
        )

        with (
            patch("bilibili_lottery.follow.load_config", return_value=config),
            patch(
                "bilibili_lottery.follow.ensure_credential",
                new=AsyncMock(return_value=object()),
            ),
            patch("bilibili_lottery.follow.BiliClient", return_value=client),
            patch("bilibili_lottery.follow.FollowFeedSource", return_value=source),
            patch("bilibili_lottery.follow._get_state", return_value=store),
            redirect_stdout(io.StringIO()),
        ):
            await cmd_follow()

        store.mark_skipped.assert_called_once()
        args, kwargs = store.mark_skipped.call_args
        self.assertEqual(args[0], "123456")
        self.assertIn("未解析到任何参与要求", kwargs["reason"])
        self.assertEqual(kwargs["action"], "follow")
        self.assertEqual(kwargs["author_uid"], 42)
        self.assertEqual(kwargs["url"], candidate.url)
        store.mark_failed.assert_not_called()
        store.mark_participated.assert_not_called()
        kwargs = source.fetch.call_args.kwargs
        self.assertEqual(kwargs["exclude_uids"], {1, 7, 8, 9, 99})


if __name__ == "__main__":
    unittest.main()
