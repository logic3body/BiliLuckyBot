import unittest
from unittest.mock import AsyncMock, patch

from bilibili_api import Credential

from bilibili_lottery.participant import (
    participate_forward_lottery,
    participate_interactive_lottery,
)


class ParticipateLotteryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cred = Credential(
            sessdata="sess",
            bili_jct="jct",
            buvid3="b3",
            buvid4="b4",
        )

    async def test_all_required_actions_succeed(self):
        follow = AsyncMock(return_value=True)
        repost = AsyncMock(return_value=True)
        comment = AsyncMock(return_value=True)
        like = AsyncMock(return_value=True)
        with (
            patch("bilibili_lottery.participant.follow_user", follow),
            patch("bilibili_lottery.participant.repost_dynamic", repost),
            patch("bilibili_lottery.participant.comment_dynamic", comment),
            patch("bilibili_lottery.participant.like_dynamic", like),
            patch("bilibili_lottery.participant.asyncio.sleep", new=AsyncMock()),
        ):
            result = await participate_forward_lottery(
                "123",
                456,
                {
                    "follow": True,
                    "repost": True,
                    "comment": True,
                    "like": True,
                },
                self.cred,
                comment_content="参与",
            )

        self.assertEqual(
            result,
            {"follow": True, "repost": True, "comment": True, "like": True},
        )
        follow.assert_awaited_once_with(456, self.cred)
        repost.assert_awaited_once_with("123", self.cred)
        comment.assert_awaited_once_with("123", "参与", self.cred)
        like.assert_awaited_once_with("123", self.cred)

    async def test_required_action_failure_raises_after_attempting_all(self):
        follow = AsyncMock(side_effect=RuntimeError("follow down"))
        repost = AsyncMock(return_value=True)
        comment = AsyncMock(return_value=True)
        with (
            patch("bilibili_lottery.participant.follow_user", follow),
            patch("bilibili_lottery.participant.repost_dynamic", repost),
            patch("bilibili_lottery.participant.comment_dynamic", comment),
            patch("bilibili_lottery.participant.asyncio.sleep", new=AsyncMock()),
        ):
            with self.assertRaisesRegex(RuntimeError, "follow"):
                await participate_forward_lottery(
                    "123",
                    456,
                    {
                        "follow": True,
                        "repost": True,
                        "comment": True,
                        "like": False,
                    },
                    self.cred,
                )

        follow.assert_awaited_once()
        repost.assert_awaited_once()
        comment.assert_awaited_once()

    async def test_optional_action_not_required(self):
        follow = AsyncMock(return_value=True)
        with (
            patch("bilibili_lottery.participant.follow_user", follow),
            patch("bilibili_lottery.participant.asyncio.sleep", new=AsyncMock()),
        ):
            result = await participate_forward_lottery(
                "123",
                456,
                {
                    "follow": True,
                    "repost": False,
                    "comment": False,
                    "like": False,
                },
                self.cred,
            )

        self.assertEqual(result, {"follow": True})

    async def test_interactive_required_failure_raises(self):
        follow = AsyncMock(return_value=True)
        repost = AsyncMock(side_effect=RuntimeError("repost down"))
        with (
            patch("bilibili_lottery.participant.follow_user", follow),
            patch("bilibili_lottery.participant.repost_dynamic", repost),
            patch("bilibili_lottery.participant.asyncio.sleep", new=AsyncMock()),
        ):
            with self.assertRaisesRegex(RuntimeError, "repost"):
                await participate_interactive_lottery("123", 456, self.cred)


if __name__ == "__main__":
    unittest.main()
