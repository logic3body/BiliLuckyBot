import unittest
from unittest.mock import AsyncMock, patch

from bilibili_api import Credential

from bilibili_lottery.bili_client import BiliRiskControlError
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

    async def test_partial_failure_retry_skips_completed_actions(self):
        follow_fail = AsyncMock(side_effect=RuntimeError("follow down"))
        repost = AsyncMock(return_value=True)
        comment = AsyncMock(return_value=True)
        completed = set()
        requirements = {
            "follow": True,
            "repost": True,
            "comment": True,
            "like": False,
        }
        with (
            patch("bilibili_lottery.participant.follow_user", follow_fail),
            patch("bilibili_lottery.participant.repost_dynamic", repost),
            patch("bilibili_lottery.participant.comment_dynamic", comment),
            patch("bilibili_lottery.participant.asyncio.sleep", new=AsyncMock()),
        ):
            with self.assertRaisesRegex(RuntimeError, "follow"):
                await participate_forward_lottery(
                    "123",
                    456,
                    requirements,
                    self.cred,
                    completed_actions=completed,
                    on_action_success=completed.add,
                )

        self.assertEqual(completed, {"repost", "comment"})

        follow_ok = AsyncMock(return_value=True)
        with (
            patch("bilibili_lottery.participant.follow_user", follow_ok),
            patch("bilibili_lottery.participant.repost_dynamic", repost),
            patch("bilibili_lottery.participant.comment_dynamic", comment),
            patch("bilibili_lottery.participant.asyncio.sleep", new=AsyncMock()),
        ):
            result = await participate_forward_lottery(
                "123",
                456,
                requirements,
                self.cred,
                completed_actions=completed,
                on_action_success=completed.add,
            )

        self.assertEqual(
            result,
            {"follow": True, "repost": True, "comment": True},
        )
        follow_ok.assert_awaited_once()
        repost.assert_awaited_once()
        comment.assert_awaited_once()

    async def test_risk_control_stops_remaining_actions(self):
        follow = AsyncMock(side_effect=BiliRiskControlError("触发风控"))
        repost = AsyncMock(return_value=True)
        with (
            patch("bilibili_lottery.participant.follow_user", follow),
            patch("bilibili_lottery.participant.repost_dynamic", repost),
            patch("bilibili_lottery.participant.asyncio.sleep", new=AsyncMock()),
        ):
            with self.assertRaises(BiliRiskControlError):
                await participate_forward_lottery(
                    "123",
                    456,
                    {"follow": True, "repost": True},
                    self.cred,
                )

        follow.assert_awaited_once()
        repost.assert_not_awaited()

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
