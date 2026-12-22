import json
import unittest
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from bilibili_api import Credential

from bilibili_lottery import credential_refresh as cr
from bilibili_lottery.utils import ensure_credential


class CorrespondPathTests(unittest.TestCase):
    def test_correspond_path_is_hex_encrypted_payload(self):
        first = cr.correspond_path(1700000000000)
        second = cr.correspond_path(1700000000000)
        other = cr.correspond_path(1700000000001)
        self.assertEqual(len(first), 256)
        self.assertEqual(len(second), 256)
        self.assertEqual(len(other), 256)
        int(first, 16)
        int(other, 16)
        self.assertNotEqual(first, other)


class CredentialRefreshHttpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = {
            "cookie_info": 0,
            "correspond": 0,
            "refresh": 0,
            "confirm": 0,
        }
        self.seen = {}
        self.info_payload = {
            "code": 0,
            "data": {"refresh": True, "timestamp": 1700000000000},
        }
        self.refresh_payload = {
            "code": 0,
            "data": {"refresh_token": "new-rt"},
        }
        self.confirm_payload = {"code": 0, "data": None}
        self.set_cookies = [
            "SESSDATA=new%2Csess; Path=/; Domain=.bilibili.com; HttpOnly",
            "bili_jct=new-jct; Path=/",
            "DedeUserID=99; Path=/",
        ]

        async def cookie_info(request):
            self.calls["cookie_info"] += 1
            self.seen["cookie_info_cookie"] = request.headers.get("Cookie", "")
            return web.json_response(self.info_payload)

        async def correspond(request):
            self.calls["correspond"] += 1
            self.seen["correspond_path"] = request.match_info["path"]
            return web.Response(
                text='<html><div id="1-name">csrf-123</div></html>',
                content_type="text/html",
            )

        async def refresh(request):
            self.calls["refresh"] += 1
            self.seen["refresh_form"] = dict(await request.post())
            self.seen["refresh_cookie"] = request.headers.get("Cookie", "")
            response = web.Response(
                text=json.dumps(self.refresh_payload),
                content_type="application/json",
            )
            for cookie in self.set_cookies:
                response.headers.add("Set-Cookie", cookie)
            return response

        async def confirm(request):
            self.calls["confirm"] += 1
            self.seen["confirm_form"] = dict(await request.post())
            self.seen["confirm_cookie"] = request.headers.get("Cookie", "")
            return web.json_response(self.confirm_payload)

        app = web.Application()
        app.router.add_get("/cookie_info", cookie_info)
        app.router.add_get("/correspond/{path}", correspond)
        app.router.add_post("/refresh", refresh)
        app.router.add_post("/confirm", confirm)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

        self.patches = [
            patch.object(cr, "COOKIE_INFO_URL", str(self.client.make_url("/cookie_info"))),
            patch.object(
                cr,
                "CORRESPOND_URL",
                str(self.client.make_url("/correspond/")) + "{correspond_path}",
            ),
            patch.object(cr, "REFRESH_URL", str(self.client.make_url("/refresh"))),
            patch.object(cr, "CONFIRM_URL", str(self.client.make_url("/confirm"))),
        ]
        for patcher in self.patches:
            patcher.start()

    async def asyncTearDown(self):
        for patcher in reversed(self.patches):
            patcher.stop()
        await self.client.close()

    def make_credential(self):
        return Credential(
            sessdata="sess%2Cold",
            bili_jct="old-jct",
            buvid3="b3",
            buvid4="b4",
            dedeuserid="42",
            ac_time_value="old-rt",
        )

    async def test_refresh_uses_server_timestamp_and_confirms_old_token(self):
        cred = self.make_credential()
        with (
            patch.object(cr.time, "time", return_value=1.0),
            patch.object(
                cr,
                "correspond_path",
                side_effect=lambda timestamp: f"path-{timestamp}",
            ) as mock_path,
        ):
            refreshed = await cr.refresh_credential(cred)

        self.assertTrue(refreshed)
        mock_path.assert_called_once_with(1700000000000)
        self.assertEqual(self.seen["correspond_path"], "path-1700000000000")
        self.assertEqual(
            self.seen["refresh_form"],
            {
                "csrf": "old-jct",
                "refresh_csrf": "csrf-123",
                "refresh_token": "old-rt",
                "source": "main_web",
            },
        )
        self.assertIn("SESSDATA=sess%2Cold", self.seen["refresh_cookie"])
        self.assertIn("bili_jct=old-jct", self.seen["refresh_cookie"])
        self.assertIn("ac_time_value=old-rt", self.seen["refresh_cookie"])
        self.assertNotIn("buvid3=b3;", self.seen["refresh_cookie"])
        self.assertEqual(
            self.seen["confirm_form"],
            {"csrf": "new-jct", "refresh_token": "old-rt"},
        )
        self.assertIn("SESSDATA=new%2Csess", self.seen["confirm_cookie"])
        self.assertIn("bili_jct=new-jct", self.seen["confirm_cookie"])
        self.assertEqual(cred.sessdata, "new%2Csess")
        self.assertEqual(cred.bili_jct, "new-jct")
        self.assertEqual(cred.dedeuserid, "99")
        self.assertEqual(cred.ac_time_value, "new-rt")
        self.assertEqual(cred.buvid3, "b3")
        self.assertEqual(cred.buvid4, "b4")
        self.assertEqual(
            self.calls,
            {"cookie_info": 1, "correspond": 1, "refresh": 1, "confirm": 1},
        )

    async def test_refresh_not_needed_returns_false(self):
        self.info_payload = {
            "code": 0,
            "data": {"refresh": False, "timestamp": 1700000000000},
        }
        cred = self.make_credential()

        self.assertFalse(await cr.refresh_credential(cred))
        self.assertEqual(
            self.calls,
            {"cookie_info": 1, "correspond": 0, "refresh": 0, "confirm": 0},
        )
        self.assertEqual(cred.ac_time_value, "old-rt")

    async def test_force_refresh_falls_back_to_local_timestamp(self):
        self.info_payload = {"code": -101, "message": "账号未登录"}
        cred = self.make_credential()
        with (
            patch.object(cr.time, "time", return_value=1700000000.123),
            patch.object(
                cr,
                "correspond_path",
                side_effect=lambda timestamp: f"path-{timestamp}",
            ) as mock_path,
        ):
            self.assertTrue(await cr.refresh_credential(cred, force=True))

        self.assertEqual(self.calls["cookie_info"], 1)
        mock_path.assert_called_once_with(1700000000123)
        self.assertEqual(self.seen["correspond_path"], "path-1700000000123")
        self.assertEqual(cred.ac_time_value, "new-rt")

    async def test_confirm_failure_leaves_old_credential_unchanged(self):
        self.confirm_payload = {"code": 1, "message": "确认失败"}
        cred = self.make_credential()

        with self.assertRaisesRegex(RuntimeError, "确认 Cookie 刷新失败"):
            await cr.refresh_credential(cred)

        self.assertEqual(cred.sessdata, "sess%2Cold")
        self.assertEqual(cred.bili_jct, "old-jct")
        self.assertEqual(cred.dedeuserid, "42")
        self.assertEqual(cred.ac_time_value, "old-rt")

    async def test_missing_refresh_token_raises(self):
        self.refresh_payload = {"code": 0, "data": {}}
        cred = self.make_credential()

        with self.assertRaisesRegex(RuntimeError, "缺少必要凭证字段"):
            await cr.refresh_credential(cred)
        self.assertEqual(cred.ac_time_value, "old-rt")
        self.assertEqual(self.calls["confirm"], 0)

    async def test_missing_local_token_raises_before_requests(self):
        cred = self.make_credential()
        cred.ac_time_value = ""

        with self.assertRaisesRegex(RuntimeError, "无法自动刷新"):
            await cr.refresh_credential(cred)
        self.assertEqual(
            self.calls,
            {"cookie_info": 0, "correspond": 0, "refresh": 0, "confirm": 0},
        )


class EnsureCredentialTests(unittest.IsolatedAsyncioTestCase):
    async def test_proactive_refresh_saves_updated_credential(self):
        cred = Credential(
            sessdata="sess",
            bili_jct="jct",
            buvid3="b3",
            buvid4="b4",
            dedeuserid="42",
            ac_time_value="old-rt",
        )
        saved = []

        async def fake_refresh(credential):
            credential.ac_time_value = "new-rt"
            return True

        with (
            patch(
                "bilibili_lottery.credential_refresh.refresh_credential",
                new=AsyncMock(side_effect=fake_refresh),
            ) as mock_refresh,
            patch(
                "bilibili_lottery.utils.save_credential",
                side_effect=saved.append,
            ),
        ):
            result = await ensure_credential(cred)

        self.assertIs(result, cred)
        mock_refresh.assert_awaited_once_with(cred)
        self.assertEqual(saved[0]["ac_time_value"], "new-rt")

    async def test_emergency_refresh_uses_force_and_saves(self):
        cred = Credential(
            sessdata="sess",
            bili_jct="jct",
            buvid3="b3",
            buvid4="b4",
            dedeuserid="42",
            ac_time_value="old-rt",
        )
        saved = []

        async def fake_refresh(credential, force=False):
            if not force:
                return False
            credential.ac_time_value = "recovered-rt"
            return True

        with (
            patch.object(cred, "check_valid", new=AsyncMock(return_value=False)),
            patch(
                "bilibili_lottery.credential_refresh.refresh_credential",
                new=AsyncMock(side_effect=fake_refresh),
            ) as mock_refresh,
            patch(
                "bilibili_lottery.utils.save_credential",
                side_effect=saved.append,
            ),
        ):
            result = await ensure_credential(cred)

        self.assertIs(result, cred)
        mock_refresh.assert_any_await(cred, force=True)
        self.assertEqual(saved[0]["ac_time_value"], "recovered-rt")


if __name__ == "__main__":
    unittest.main()
