import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from bilibili_api.login_v2 import QrCodeLoginEvents

from bilibili_lottery.qr_login import (
    QrLoginSession,
    _poll_events,
    credential_from_cookies,
    credential_from_query_url,
    extract_refresh_token,
    fetch_crossdomain_cookies,
    make_qr_png,
    parse_qr_events,
    parse_set_cookie_headers,
)


class QrLoginHelperTests(unittest.TestCase):
    def test_parse_qr_events(self):
        self.assertEqual(parse_qr_events({"code": 86101}), QrCodeLoginEvents.SCAN)
        self.assertEqual(parse_qr_events({"code": 86090}), QrCodeLoginEvents.CONF)
        self.assertEqual(parse_qr_events({"code": 86038}), QrCodeLoginEvents.TIMEOUT)
        self.assertEqual(parse_qr_events({"code": 0}), QrCodeLoginEvents.DONE)

    def test_parse_set_cookie_headers(self):
        cookies = parse_set_cookie_headers(
            [
                "SESSDATA=sess%2Cx; Path=/; Domain=.bilibili.com; HttpOnly",
                "bili_jct=abc==; Path=/",
                "flag; Path=/",
                "buvid3=first",
                "buvid3=second; Path=/",
            ]
        )
        self.assertEqual(
            cookies,
            {"SESSDATA": "sess%2Cx", "bili_jct": "abc==", "buvid3": "second"},
        )

    def test_credential_from_query_url(self):
        url = (
            "https://passport.bilibili.com/x/passport-login/web/crossDomain"
            "?DedeUserID=42&bili_jct=jct&SESSDATA=sess%2Cdata"
            "&ac_time_value=ac-from-url"
        )
        cred = credential_from_query_url(url, "refresh-token")
        self.assertEqual(cred.sessdata, "sess%2Cdata")
        self.assertEqual(cred.bili_jct, "jct")
        self.assertEqual(cred.dedeuserid, "42")
        self.assertEqual(cred.ac_time_value, "refresh-token")

    def test_credential_from_old_query_without_refresh_token(self):
        url = "https://x.test/?bili_jct=jct&SESSDATA=sess&ac_time_value=ac"
        cred = credential_from_query_url(url)
        self.assertEqual(cred.ac_time_value, "ac")

    def test_credential_from_query_url_refresh_token_fallback(self):
        url = "https://x.test/?bili_jct=jct&SESSDATA=sess&refresh_token=rt"
        cred = credential_from_query_url(url)
        self.assertEqual(cred.ac_time_value, "rt")

    def test_extract_refresh_token(self):
        self.assertEqual(
            extract_refresh_token({"refresh_token": " rt "}), "rt"
        )
        self.assertEqual(
            extract_refresh_token({"data": {"refresh_token": "nested"}}),
            "nested",
        )
        self.assertEqual(
            extract_refresh_token(
                {"url": "https://x.test/cross?refresh_token=url-token"}
            ),
            "url-token",
        )
        self.assertEqual(
            extract_refresh_token(
                {"url": "https://x.test/cross?ac_time_value=ac-url"}
            ),
            "ac-url",
        )
        self.assertEqual(extract_refresh_token({}), "")

    def test_credential_from_cookies(self):
        cred = credential_from_cookies(
            {
                "SESSDATA": "sess%2Cdata",
                "bili_jct": "jct",
                "DedeUserID": "42",
                "buvid3": "b3",
                "buvid4": "b4",
            },
            "refresh-token",
        )
        self.assertEqual(cred.sessdata, "sess%2Cdata")
        self.assertEqual(cred.bili_jct, "jct")
        self.assertEqual(cred.dedeuserid, "42")
        self.assertEqual(cred.buvid3, "b3")
        self.assertEqual(cred.buvid4, "b4")
        self.assertEqual(cred.ac_time_value, "refresh-token")

    def test_credential_from_cookies_accepts_refresh_token_cookie(self):
        cred = credential_from_cookies(
            {
                "SESSDATA": "sess",
                "bili_jct": "jct",
                "DedeUserID": "42",
                "refresh_token": "cookie-rt",
            }
        )
        self.assertEqual(cred.ac_time_value, "cookie-rt")

    def test_make_qr_png(self):
        data = make_qr_png("https://passport.bilibili.com/h5-app/passport/login/scan")
        self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertGreater(len(data), 100)


class FetchCrossdomainCookiesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.seen = {}

        async def cross(request):
            self.seen["ua"] = request.headers.get("User-Agent", "")
            resp = web.Response(status=302)
            resp.headers["Location"] = "/target"
            resp.headers.add("Set-Cookie", "SESSDATA=sess%2Cdata; Path=/; HttpOnly")
            resp.headers.add("Set-Cookie", "bili_jct=jct; Path=/")
            resp.headers.add("Set-Cookie", "DedeUserID=42; Path=/")
            return resp

        async def target(request):
            self.seen["followed"] = True
            return web.Response(text="should not happen")

        app = web.Application()
        app.router.add_get("/cross", cross)
        app.router.add_get("/target", target)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()

    async def test_extracts_cookies_without_following_redirect(self):
        url = str(self.client.make_url("/cross"))
        cookies = await fetch_crossdomain_cookies(url)
        self.assertEqual(
            cookies,
            {"SESSDATA": "sess%2Cdata", "bili_jct": "jct", "DedeUserID": "42"},
        )
        self.assertIn("Mozilla/5.0", self.seen["ua"])
        self.assertNotIn("followed", self.seen)


class QrLoginSessionTests(unittest.IsolatedAsyncioTestCase):
    async def test_new_crossdomain_success_and_cache(self):
        cookies = {
            "SESSDATA": "sess%2Cdata",
            "bili_jct": "jct",
            "DedeUserID": "42",
            "buvid3": "b3",
            "buvid4": "b4",
        }
        validator = AsyncMock(return_value=True)
        with (
            patch(
                "bilibili_lottery.qr_login._fetch_new_qr",
                new=AsyncMock(
                    return_value={
                        "url": "https://passport.bilibili.com/scan",
                        "qrcode_key": "qr-key",
                    }
                ),
            ) as mock_new,
            patch(
                "bilibili_lottery.qr_login._poll_events",
                new=AsyncMock(
                    return_value={
                        "code": 0,
                        "url": "https://passport.biligame.com/cross?ticket=t",
                        "refresh_token": "rt",
                    }
                ),
            ) as mock_poll,
            patch(
                "bilibili_lottery.qr_login.fetch_crossdomain_cookies",
                new=AsyncMock(return_value=cookies),
            ) as mock_cross,
            patch(
                "bilibili_lottery.qr_login.get_buvid",
                new=AsyncMock(return_value=("fallback3", "fallback4")),
            ),
        ):
            session = QrLoginSession(credential_validator=validator)
            await session.generate_qrcode()
            self.assertTrue(session.get_qrcode_png().startswith(b"\x89PNG"))
            self.assertEqual(
                session.get_login_url(), "https://passport.bilibili.com/scan"
            )

            state = await session.check_state()
            self.assertEqual(state, QrCodeLoginEvents.DONE)
            self.assertEqual(mock_new.await_count, 1)
            mock_poll.assert_awaited_once_with("qr-key")
            mock_cross.assert_awaited_once_with(
                "https://passport.biligame.com/cross?ticket=t"
            )
            cred = session.get_credential()
            self.assertEqual(cred.sessdata, "sess%2Cdata")
            self.assertEqual(cred.bili_jct, "jct")
            self.assertEqual(cred.dedeuserid, "42")
            self.assertEqual(cred.buvid3, "b3")
            self.assertEqual(cred.buvid4, "b4")
            self.assertEqual(cred.ac_time_value, "rt")
            validator.assert_awaited_once_with(cred)

            self.assertEqual(await session.check_state(), QrCodeLoginEvents.DONE)
            self.assertEqual(mock_poll.await_count, 1)

    async def test_old_query_format_skips_crossdomain_fetch(self):
        old_url = (
            "https://passport.bilibili.com/x/passport-login/web/crossDomain"
            "?DedeUserID=42&bili_jct=jct&SESSDATA=sess%2Cdata"
        )
        validator = AsyncMock(return_value=True)
        with (
            patch(
                "bilibili_lottery.qr_login._fetch_new_qr",
                new=AsyncMock(
                    return_value={"url": "https://scan.test/qr", "qrcode_key": "key"}
                ),
            ),
            patch(
                "bilibili_lottery.qr_login._poll_events",
                new=AsyncMock(return_value={"code": 0, "url": old_url}),
            ),
            patch(
                "bilibili_lottery.qr_login.fetch_crossdomain_cookies",
                new=AsyncMock(),
            ) as mock_cross,
            patch(
                "bilibili_lottery.qr_login.get_buvid",
                new=AsyncMock(return_value=("b3", "b4")),
            ),
        ):
            session = QrLoginSession(credential_validator=validator)
            await session.generate_qrcode()
            self.assertEqual(await session.check_state(), QrCodeLoginEvents.DONE)
            mock_cross.assert_not_awaited()
            cred = session.get_credential()
            self.assertEqual(cred.sessdata, "sess%2Cdata")
            self.assertEqual(cred.bili_jct, "jct")
            self.assertEqual(cred.buvid3, "b3")
            self.assertEqual(cred.buvid4, "b4")

    async def test_missing_buvid_is_filled(self):
        cookies = {
            "SESSDATA": "sess",
            "bili_jct": "jct",
            "DedeUserID": "42",
        }
        with (
            patch(
                "bilibili_lottery.qr_login._fetch_new_qr",
                new=AsyncMock(
                    return_value={"url": "https://scan.test/qr", "qrcode_key": "key"}
                ),
            ),
            patch(
                "bilibili_lottery.qr_login._poll_events",
                new=AsyncMock(
                    return_value={"code": 0, "url": "https://cross.test/ticket"}
                ),
            ),
            patch(
                "bilibili_lottery.qr_login.fetch_crossdomain_cookies",
                new=AsyncMock(return_value=cookies),
            ),
            patch(
                "bilibili_lottery.qr_login.get_buvid",
                new=AsyncMock(return_value=("b3", "b4")),
            ) as mock_buvid,
        ):
            session = QrLoginSession(credential_validator=AsyncMock(return_value=True))
            await session.generate_qrcode()
            self.assertEqual(await session.check_state(), QrCodeLoginEvents.DONE)
            cred = session.get_credential()
            self.assertEqual(cred.buvid3, "b3")
            self.assertEqual(cred.buvid4, "b4")
            mock_buvid.assert_awaited_once()

    async def test_poll_events_passes_source(self):
        future = asyncio.get_running_loop().create_future()
        future.set_result({"code": 86101})
        api_instance = MagicMock()
        api_instance.update_params.return_value = api_instance
        api_instance.result = future
        with patch(
            "bilibili_lottery.qr_login.Api", return_value=api_instance
        ) as api_cls:
            result = await _poll_events("qr-key")

        self.assertEqual(result, {"code": 86101})
        api_cls.assert_called_once()
        api_instance.update_params.assert_called_once_with(
            qrcode_key="qr-key", source="main-fe-header"
        )

    async def test_crossdomain_cookie_refresh_token_is_captured(self):
        cookies = {
            "SESSDATA": "sess",
            "bili_jct": "jct",
            "DedeUserID": "42",
            "buvid3": "b3",
            "buvid4": "b4",
            "refresh_token": "cookie-rt",
        }
        with (
            patch(
                "bilibili_lottery.qr_login._fetch_new_qr",
                new=AsyncMock(
                    return_value={"url": "https://scan.test/qr", "qrcode_key": "key"}
                ),
            ),
            patch(
                "bilibili_lottery.qr_login._poll_events",
                new=AsyncMock(
                    return_value={"code": 0, "url": "https://cross.test/ticket"}
                ),
            ),
            patch(
                "bilibili_lottery.qr_login.fetch_crossdomain_cookies",
                new=AsyncMock(return_value=cookies),
            ),
        ):
            session = QrLoginSession(credential_validator=AsyncMock(return_value=True))
            await session.generate_qrcode()
            self.assertEqual(await session.check_state(), QrCodeLoginEvents.DONE)
            self.assertEqual(session.get_credential().ac_time_value, "cookie-rt")

    async def test_non_success_state_returns_early(self):
        validator = AsyncMock(return_value=True)
        with (
            patch(
                "bilibili_lottery.qr_login._fetch_new_qr",
                new=AsyncMock(
                    return_value={"url": "https://scan.test/qr", "qrcode_key": "key"}
                ),
            ),
            patch(
                "bilibili_lottery.qr_login._poll_events",
                new=AsyncMock(return_value={"code": 86101}),
            ),
        ):
            session = QrLoginSession(credential_validator=validator)
            await session.generate_qrcode()
            self.assertEqual(await session.check_state(), QrCodeLoginEvents.SCAN)
            with self.assertRaises(RuntimeError):
                session.get_credential()
            validator.assert_not_awaited()

    async def test_empty_cookie_raises_and_does_not_validate(self):
        validator = AsyncMock(return_value=False)
        with (
            patch(
                "bilibili_lottery.qr_login._fetch_new_qr",
                new=AsyncMock(
                    return_value={"url": "https://scan.test/qr", "qrcode_key": "key"}
                ),
            ),
            patch(
                "bilibili_lottery.qr_login._poll_events",
                new=AsyncMock(
                    return_value={"code": 0, "url": "https://cross.test/ticket"}
                ),
            ),
            patch(
                "bilibili_lottery.qr_login.fetch_crossdomain_cookies",
                new=AsyncMock(return_value={"SESSDATA": "", "bili_jct": ""}),
            ),
            patch(
                "bilibili_lottery.qr_login.get_buvid",
                new=AsyncMock(),
            ) as mock_buvid,
        ):
            session = QrLoginSession(credential_validator=validator)
            await session.generate_qrcode()
            with self.assertRaisesRegex(RuntimeError, "未获取到有效 Cookie"):
                await session.check_state()
            validator.assert_not_awaited()
            mock_buvid.assert_not_awaited()
            with self.assertRaises(RuntimeError):
                session.get_credential()

    async def test_validation_failure_raises(self):
        cookies = {
            "SESSDATA": "sess",
            "bili_jct": "jct",
            "buvid3": "b3",
            "buvid4": "b4",
        }
        with (
            patch(
                "bilibili_lottery.qr_login._fetch_new_qr",
                new=AsyncMock(
                    return_value={"url": "https://scan.test/qr", "qrcode_key": "key"}
                ),
            ),
            patch(
                "bilibili_lottery.qr_login._poll_events",
                new=AsyncMock(
                    return_value={"code": 0, "url": "https://cross.test/ticket"}
                ),
            ),
            patch(
                "bilibili_lottery.qr_login.fetch_crossdomain_cookies",
                new=AsyncMock(return_value=cookies),
            ),
        ):
            session = QrLoginSession(credential_validator=AsyncMock(return_value=False))
            await session.generate_qrcode()
            with self.assertRaisesRegex(RuntimeError, "校验失败"):
                await session.check_state()

    async def test_generate_missing_fields_raises(self):
        with patch(
            "bilibili_lottery.qr_login._fetch_new_qr",
            new=AsyncMock(return_value={"url": ""}),
        ):
            session = QrLoginSession(credential_validator=AsyncMock(return_value=True))
            with self.assertRaisesRegex(RuntimeError, "缺少必要字段"):
                await session.generate_qrcode()


if __name__ == "__main__":
    unittest.main()
