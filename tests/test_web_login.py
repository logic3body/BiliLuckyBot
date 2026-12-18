import json
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from aiohttp.test_utils import TestClient, TestServer
from bilibili_api.login_v2 import QrCodeLoginEvents

from bilibili_lottery.utils import credential_to_dict, save_credential
from bilibili_lottery.web_login import (
    STATE_CONFIRM,
    STATE_ERROR,
    STATE_EXPIRED,
    STATE_SUCCESS,
    STATE_WAITING,
    WebLoginSession,
    create_app,
)


class FakeQr:
    def __init__(self, events, fail_generate=None, fail_check=None):
        self.events = list(events)
        self.fail_generate = fail_generate
        self.fail_check = fail_check
        self.calls = 0
        self.credential = SimpleNamespace(
            sessdata="sess",
            bili_jct="jct",
            buvid3="buvid3",
            buvid4="buvid4",
            dedeuserid="uid",
            ac_time_value="refresh",
        )

    async def generate_qrcode(self):
        if self.fail_generate:
            raise RuntimeError(self.fail_generate)

    def get_qrcode_png(self):
        return b"PNGDATA"

    async def check_state(self):
        self.calls += 1
        if self.fail_check:
            raise RuntimeError(self.fail_check)
        if len(self.events) > 1:
            return self.events.pop(0)
        return self.events[0]

    def get_credential(self):
        return self.credential


class CredentialSaveTests(unittest.TestCase):
    def test_credential_to_dict(self):
        cred = FakeQr([]).credential
        self.assertEqual(
            credential_to_dict(cred),
            {
                "sessdata": "sess",
                "bili_jct": "jct",
                "buvid3": "buvid3",
                "buvid4": "buvid4",
                "dedeuserid": "uid",
                "ac_time_value": "refresh",
            },
        )

    def test_save_credential_atomic_and_private(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "credential.json"
            save_credential({"sessdata": "x"}, path)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"sessdata": "x"})
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertFalse(path.with_name(path.name + ".tmp").exists())

    def test_save_credential_overwrites(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "credential.json"
            save_credential({"sessdata": "old"}, path)
            save_credential({"sessdata": "new"}, path)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"sessdata": "new"})


class WebLoginSessionTests(unittest.IsolatedAsyncioTestCase):
    async def test_state_transitions_and_save(self):
        qr = FakeQr(
            [
                QrCodeLoginEvents.SCAN,
                QrCodeLoginEvents.CONF,
                QrCodeLoginEvents.DONE,
            ]
        )
        saved = []
        session = WebLoginSession(qr_factory=lambda: qr, credential_saver=saved.append)

        self.assertEqual(session.snapshot()["state"], "loading")
        result = await session.refresh()
        self.assertEqual(result["state"], STATE_WAITING)
        self.assertEqual(session.qr_png, b"PNGDATA")

        self.assertEqual((await session.poll())["state"], STATE_WAITING)
        self.assertEqual((await session.poll())["state"], STATE_CONFIRM)
        self.assertEqual((await session.poll())["state"], STATE_SUCCESS)
        self.assertEqual(saved, [qr.credential])
        self.assertEqual(qr.calls, 3)

        # 成功后不再重复查询或重复保存
        self.assertEqual((await session.poll())["state"], STATE_SUCCESS)
        self.assertEqual(qr.calls, 3)
        self.assertEqual(len(saved), 1)

    async def test_success_without_refresh_token_warns(self):
        qr = FakeQr([QrCodeLoginEvents.DONE])
        qr.credential.ac_time_value = ""
        saved = []
        session = WebLoginSession(qr_factory=lambda: qr, credential_saver=saved.append)
        await session.refresh()
        result = await session.poll()
        self.assertEqual(result["state"], STATE_SUCCESS)
        self.assertIn("自动刷新令牌", result["message"])
        self.assertEqual(saved, [qr.credential])

    async def test_timeout_then_refresh(self):
        created = []

        def factory():
            qr = FakeQr([QrCodeLoginEvents.TIMEOUT])
            created.append(qr)
            return qr

        session = WebLoginSession(qr_factory=factory, credential_saver=lambda c: None)
        await session.refresh()
        self.assertEqual((await session.poll())["state"], STATE_EXPIRED)
        self.assertEqual((await session.poll())["state"], STATE_EXPIRED)
        self.assertEqual(created[0].calls, 1)

        result = await session.refresh()
        self.assertEqual(result["state"], STATE_WAITING)
        self.assertEqual(len(created), 2)
        self.assertEqual(session.qr_png, b"PNGDATA")

    async def test_generate_failure(self):
        session = WebLoginSession(
            qr_factory=lambda: FakeQr([], fail_generate="network down"),
            credential_saver=lambda c: None,
        )
        with self.assertRaises(RuntimeError):
            await session.refresh()
        snapshot = session.snapshot()
        self.assertEqual(snapshot["state"], STATE_ERROR)
        self.assertIn("network down", snapshot["message"])
        self.assertIsNone(session.qr_png)

    async def test_check_failure(self):
        qr = FakeQr([QrCodeLoginEvents.SCAN], fail_check="api error")
        session = WebLoginSession(qr_factory=lambda: qr, credential_saver=lambda c: None)
        await session.refresh()
        result = await session.poll()
        self.assertEqual(result["state"], STATE_ERROR)
        self.assertIn("api error", result["message"])

    async def test_save_failure(self):
        qr = FakeQr([QrCodeLoginEvents.DONE])
        saved = []

        def bad_saver(cred):
            saved.append(cred)
            raise OSError("disk full")

        session = WebLoginSession(qr_factory=lambda: qr, credential_saver=bad_saver)
        await session.refresh()
        result = await session.poll()
        self.assertEqual(result["state"], STATE_ERROR)
        self.assertIn("disk full", result["message"])
        self.assertEqual(len(saved), 1)


class WebLoginHttpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.qr = FakeQr([QrCodeLoginEvents.SCAN, QrCodeLoginEvents.DONE])
        self.saved = []
        self.success_calls = []
        self.session = WebLoginSession(
            qr_factory=lambda: self.qr, credential_saver=self.saved.append
        )
        app = create_app(self.session, on_success=lambda: self.success_calls.append(True))
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()

    async def test_full_http_flow(self):
        resp = await self.client.get("/qr.png")
        self.assertEqual(resp.status, 404)

        resp = await self.client.get("/")
        self.assertEqual(resp.status, 200)
        html = await resp.text()
        self.assertIn("B站扫码登录", html)

        resp = await self.client.post("/api/refresh")
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertEqual(data["state"], STATE_WAITING)

        resp = await self.client.get("/qr.png")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.headers["Content-Type"], "image/png")
        self.assertEqual(await resp.read(), b"PNGDATA")

        resp = await self.client.get("/api/status")
        data = await resp.json()
        self.assertEqual(data["state"], STATE_WAITING)

        resp = await self.client.get("/api/status")
        data = await resp.json()
        self.assertEqual(data["state"], STATE_SUCCESS)
        self.assertEqual(len(self.saved), 1)
        self.assertEqual(self.success_calls, [True])

        resp = await self.client.get("/api/status")
        data = await resp.json()
        self.assertEqual(data["state"], STATE_SUCCESS)
        self.assertEqual(self.success_calls, [True])

    async def test_status_before_refresh(self):
        resp = await self.client.get("/api/status")
        data = await resp.json()
        self.assertEqual(data["state"], "loading")


class WebLoginHttpErrorTests(unittest.IsolatedAsyncioTestCase):
    async def test_refresh_failure_returns_502(self):
        session = WebLoginSession(
            qr_factory=lambda: FakeQr([], fail_generate="boom"),
            credential_saver=lambda c: None,
        )
        client = TestClient(TestServer(create_app(session)))
        await client.start_server()
        try:
            resp = await client.post("/api/refresh")
            self.assertEqual(resp.status, 502)
            data = await resp.json()
            self.assertEqual(data["state"], STATE_ERROR)
            self.assertIn("boom", data["message"])
        finally:
            await client.close()


if __name__ == "__main__":
    unittest.main()
