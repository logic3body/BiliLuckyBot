import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from bilibili_api import Credential, user
from bilibili_api.comment import CommentResourceType
from bilibili_api.dynamic import DynamicType

from bilibili_lottery.bili_client import BiliClient, get_hot_dynamics


class BiliClientTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cred = Credential(
            sessdata="sess",
            bili_jct="jct",
            buvid3="b3",
            buvid4="b4",
        )
        self.client = BiliClient(self.cred)

    async def test_check_cookie_valid(self):
        with patch.object(
            self.cred, "check_valid", new=AsyncMock(return_value=True)
        ) as mock_valid:
            result = await self.client.check_cookie_valid()
        self.assertTrue(result)
        mock_valid.assert_awaited_once()

    async def test_retry_then_success(self):
        mock_get_at = AsyncMock(side_effect=[RuntimeError("boom"), {"items": [1]}])
        with (
            patch("bilibili_lottery.bili_client.session.get_at", mock_get_at),
            patch(
                "bilibili_lottery.bili_client.asyncio.sleep",
                new=AsyncMock(),
            ) as mock_sleep,
        ):
            result = await self.client.get_at_notifications()

        self.assertEqual(result, {"items": [1]})
        self.assertEqual(mock_get_at.await_count, 2)
        self.assertIs(mock_get_at.await_args_list[0].args[0], self.cred)
        mock_sleep.assert_awaited_once()

    async def test_exhausted_retries_raise(self):
        mock_get_at = AsyncMock(side_effect=RuntimeError("down"))
        with (
            patch("bilibili_lottery.bili_client.session.get_at", mock_get_at),
            patch(
                "bilibili_lottery.bili_client.asyncio.sleep",
                new=AsyncMock(),
            ) as mock_sleep,
        ):
            with self.assertRaises(RuntimeError):
                await self.client.get_at_notifications()

        self.assertEqual(mock_get_at.await_count, 3)
        self.assertEqual(mock_sleep.await_count, 2)

    async def test_get_self_info(self):
        mock_info = AsyncMock(return_value={"mid": 123})
        with patch("bilibili_lottery.bili_client.user.get_self_info", mock_info):
            result = await self.client.get_self_info()
        self.assertEqual(result, {"mid": 123})
        mock_info.assert_awaited_once_with(self.cred)

    async def test_get_hot_dynamics(self):
        captured = {}

        class FakeApi:
            def __init__(self, **kwargs):
                captured["credential"] = kwargs.get("credential")

            def update_params(self, **params):
                captured["params"] = params
                return self

            @property
            async def result(self):
                return {"items": [{"id_str": "1"}]}

        with patch("bilibili_lottery.bili_client.Api", FakeApi):
            items = await self.client.get_hot_dynamics(page=2)

        self.assertEqual(items, [{"id_str": "1"}])
        self.assertIs(captured["credential"], self.cred)
        self.assertEqual(captured["params"]["page"], 2)
        self.assertEqual(captured["params"]["features"], "itemOpusStyle")

    async def test_standalone_get_hot_dynamics(self):
        mock_method = AsyncMock(return_value=[{"id_str": "1"}])
        with patch.object(BiliClient, "get_hot_dynamics", mock_method):
            items = await get_hot_dynamics(self.cred, page=2, retry=4)
        self.assertEqual(items, [{"id_str": "1"}])
        mock_method.assert_awaited_once_with(page=2)

    async def test_dynamic_list_and_opus_info(self):
        fake_list = [MagicMock()]
        mock_page_list = AsyncMock(return_value=fake_list)
        with patch(
            "bilibili_lottery.bili_client.dynamic.get_dynamic_page_list",
            mock_page_list,
        ):
            result = await self.client.get_user_dynamic_list(777)
        self.assertIs(result, fake_list)
        mock_page_list.assert_awaited_once_with(
            host_mid=777, credential=self.cred
        )

        fake_opus = MagicMock()
        fake_opus.get_info = AsyncMock(return_value={"item": {"id_str": "1"}})
        fake_dynamic = MagicMock()
        fake_dynamic.turn_to_opus.return_value = fake_opus
        opus_info = await self.client.get_opus_info(fake_dynamic)
        self.assertEqual(opus_info, {"item": {"id_str": "1"}})
        fake_dynamic.turn_to_opus.assert_called_once_with()

    async def test_feed_page_methods(self):
        mock_page = AsyncMock(return_value={"items": []})
        with patch(
            "bilibili_lottery.bili_client.dynamic.get_dynamic_page_info",
            mock_page,
        ):
            result = await self.client.get_follow_feed_page(offset=77)
            self.assertEqual(result, {"items": []})
            mock_page.assert_awaited_once_with(
                credential=self.cred,
                _type=DynamicType.ALL,
                offset=77,
            )

            mock_page.reset_mock()
            result = await self.client.get_user_feed_page(123, offset=88)
            self.assertEqual(result, {"items": []})
            mock_page.assert_awaited_once_with(
                credential=self.cred,
                host_mid=123,
                offset=88,
            )

    async def test_get_dynamic_info(self):
        fake_dynamic = MagicMock()
        fake_dynamic.get_info = AsyncMock(return_value={"modules": {}})
        fake_cls = MagicMock(return_value=fake_dynamic)
        with patch("bilibili_lottery.bili_client.dynamic.Dynamic", fake_cls):
            result = await self.client.get_dynamic_info("999")
        self.assertEqual(result, {"modules": {}})
        fake_cls.assert_called_once_with(
            dynamic_id="999", credential=self.cred
        )
        fake_dynamic.get_info.assert_awaited_once_with()

    async def test_follow_user_new_and_retry(self):
        fake_user = MagicMock()
        fake_user.modify_relation = AsyncMock(side_effect=[RuntimeError("x"), None])
        fake_cls = MagicMock(return_value=fake_user)
        with (
            patch("bilibili_lottery.bili_client.user.User", fake_cls),
            patch(
                "bilibili_lottery.bili_client.asyncio.sleep",
                new=AsyncMock(),
            ) as mock_sleep,
        ):
            result = await self.client.follow_user(456)

        self.assertTrue(result)
        fake_cls.assert_called_with(uid=456, credential=self.cred)
        self.assertEqual(fake_user.modify_relation.await_count, 2)
        self.assertEqual(
            fake_user.modify_relation.await_args.args[0],
            user.RelationType.SUBSCRIBE,
        )
        mock_sleep.assert_awaited_once()

    async def test_follow_user_already_followed_not_retried(self):
        fake_user = MagicMock()
        fake_user.modify_relation = AsyncMock(
            side_effect=RuntimeError("22014: already followed")
        )
        with (
            patch(
                "bilibili_lottery.bili_client.user.User",
                MagicMock(return_value=fake_user),
            ),
            patch(
                "bilibili_lottery.bili_client.asyncio.sleep",
                new=AsyncMock(),
            ) as mock_sleep,
        ):
            result = await self.client.follow_user(456)

        self.assertFalse(result)
        self.assertEqual(fake_user.modify_relation.await_count, 1)
        mock_sleep.assert_not_awaited()

    async def test_write_operations(self):
        fake_dynamic = MagicMock()
        fake_dynamic.repost = AsyncMock(return_value="ok")
        fake_dynamic.set_like = AsyncMock(return_value="ok")
        fake_dynamic.delete = AsyncMock(return_value="ok")
        fake_cls = MagicMock(return_value=fake_dynamic)

        mock_comment = AsyncMock(return_value={"rpid": 1})
        with (
            patch("bilibili_lottery.bili_client.dynamic.Dynamic", fake_cls),
            patch("bilibili_lottery.bili_client.send_comment", mock_comment),
        ):
            await self.client.repost_dynamic("111")
            await self.client.comment_dynamic("111", "参与抽奖")
            await self.client.like_dynamic("111")
            await self.client.delete_dynamic("111")

        fake_dynamic.repost.assert_awaited_once_with()
        fake_dynamic.set_like.assert_awaited_once_with()
        fake_dynamic.delete.assert_awaited_once_with()
        mock_comment.assert_awaited_once_with(
            text="参与抽奖",
            oid=111,
            type_=CommentResourceType.DYNAMIC,
            credential=self.cred,
        )
        self.assertEqual(fake_cls.call_count, 3)


if __name__ == "__main__":
    unittest.main()
