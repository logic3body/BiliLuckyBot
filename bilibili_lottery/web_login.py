"""本地 Web 扫码登录服务"""

import asyncio

from aiohttp import web
from bilibili_api.login_v2 import QrCodeLoginEvents

from .qr_login import QrLoginSession
from .redact import sanitize_error
from .utils import credential_to_dict, save_credential

STATE_WAITING = "waiting"
STATE_CONFIRM = "confirm"
STATE_EXPIRED = "expired"
STATE_SUCCESS = "success"
STATE_ERROR = "error"

_LOGIN_PAGE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>B站扫码登录</title>
<style>
  * { box-sizing: border-box; }
  body {
    margin: 0;
    min-height: 100vh;
    display: flex;
    align-items: center;
    justify-content: center;
    background: linear-gradient(135deg, #fdf2f8 0%, #eff6ff 100%);
    color: #1f2937;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
  }
  .card {
    width: min(420px, calc(100vw - 32px));
    padding: 32px 28px 24px;
    border-radius: 20px;
    background: #fff;
    box-shadow: 0 20px 60px rgba(30, 64, 175, 0.12);
    text-align: center;
  }
  h1 { margin: 0 0 8px; font-size: 24px; }
  .subtitle { margin: 0 0 24px; color: #6b7280; font-size: 14px; }
  .qr-wrap {
    min-height: 240px;
    display: flex;
    align-items: center;
    justify-content: center;
    padding: 16px;
    border: 1px solid #e5e7eb;
    border-radius: 16px;
    background: #fafafa;
  }
  #qr { width: 208px; height: 208px; object-fit: contain; }
  #qr-placeholder { color: #6b7280; font-size: 14px; }
  .status {
    margin: 20px 0 12px;
    min-height: 22px;
    font-size: 15px;
    font-weight: 600;
  }
  .status.waiting { color: #2563eb; }
  .status.confirm { color: #d97706; }
  .status.success { color: #059669; }
  .status.expired, .status.error { color: #dc2626; }
  button {
    width: 100%;
    padding: 11px 16px;
    border: 0;
    border-radius: 10px;
    background: #fb7299;
    color: #fff;
    font-size: 15px;
    font-weight: 600;
    cursor: pointer;
  }
  button:hover { background: #f45d8b; }
  button:disabled { opacity: 0.6; cursor: wait; }
  .note { margin: 18px 0 0; color: #9ca3af; font-size: 12px; }
</style>
</head>
<body>
<main class="card">
  <h1>B站扫码登录</h1>
  <p class="subtitle">使用哔哩哔哩 App 扫描二维码</p>
  <div class="qr-wrap">
    <img id="qr" alt="登录二维码">
    <div id="qr-placeholder" hidden>二维码加载中...</div>
  </div>
  <p id="status" class="status waiting">正在加载二维码...</p>
  <button id="refresh" type="button" hidden>刷新二维码</button>
  <p class="note">登录成功后会自动保存凭证并退出，可关闭本页面。</p>
</main>
<script>
(function () {
  var img = document.getElementById("qr");
  var placeholder = document.getElementById("qr-placeholder");
  var statusEl = document.getElementById("status");
  var refreshBtn = document.getElementById("refresh");
  var stopped = false;
  var timer = null;

  function apply(data) {
    var state = data.state || "error";
    statusEl.textContent = data.message || "";
    statusEl.className = "status " + state;
    var needsRefresh = state === "expired" || state === "error";
    refreshBtn.hidden = !needsRefresh;

    if (state === "success") {
      img.style.display = "none";
      placeholder.hidden = false;
      placeholder.textContent = "登录成功";
    } else if (needsRefresh) {
      img.style.display = "none";
      placeholder.hidden = false;
      placeholder.textContent = state === "expired" ? "二维码已过期" : "二维码暂不可用";
    } else {
      placeholder.hidden = true;
      img.style.display = "";
    }
  }

  function loadQr() {
    img.style.display = "";
    placeholder.hidden = true;
    img.src = "/qr.png?t=" + Date.now();
  }

  img.addEventListener("error", function () {
    img.style.display = "none";
    placeholder.hidden = false;
    placeholder.textContent = "二维码暂不可用";
  });

  async function poll() {
    if (stopped) return;
    try {
      var resp = await fetch("/api/status", { cache: "no-store" });
      var data = await resp.json();
      apply(data);
      if (data.state === "success") {
        stopped = true;
        return;
      }
    } catch (err) {
      apply({ state: "error", message: "无法连接本地服务，请确认脚本仍在运行" });
    }
    timer = setTimeout(poll, 1500);
  }

  refreshBtn.addEventListener("click", async function () {
    refreshBtn.disabled = true;
    refreshBtn.textContent = "刷新中...";
    try {
      var resp = await fetch("/api/refresh", { method: "POST" });
      var data = await resp.json();
      if (data.state !== "error") {
        loadQr();
      }
      apply(data);
      if (!stopped) {
        clearTimeout(timer);
        poll();
      }
    } catch (err) {
      apply({ state: "error", message: "刷新失败，请检查网络后重试" });
    } finally {
      refreshBtn.disabled = false;
      refreshBtn.textContent = "刷新二维码";
    }
  });

  loadQr();
  poll();
})();
</script>
</body>
</html>
"""


class WebLoginSession:
    """封装二维码生成、状态轮询和凭证保存"""

    def __init__(self, qr_factory=None, credential_saver=None):
        self._qr_factory = qr_factory or QrLoginSession
        self._credential_saver = credential_saver or (
            lambda cred: save_credential(credential_to_dict(cred))
        )
        self._qr = None
        self._qr_png = None
        self._state = "loading"
        self._message = "正在生成二维码..."
        self._lock = asyncio.Lock()

    @property
    def qr_png(self):
        return self._qr_png

    def snapshot(self) -> dict:
        return {"state": self._state, "message": self._message}

    async def refresh(self) -> dict:
        """重新生成二维码"""
        async with self._lock:
            qr = self._qr_factory()
            try:
                await qr.generate_qrcode()
                self._qr = qr
                self._qr_png = qr.get_qrcode_png()
            except Exception as exc:
                self._qr = None
                self._qr_png = None
                self._state = STATE_ERROR
                self._message = f"生成二维码失败: {sanitize_error(exc)}"
                raise
            self._state = STATE_WAITING
            self._message = "请使用哔哩哔哩 App 扫描二维码"
            return self.snapshot()

    async def poll(self) -> dict:
        """查询当前二维码状态，成功时保存凭证"""
        async with self._lock:
            if self._qr is None or self._state in (
                STATE_SUCCESS,
                STATE_EXPIRED,
                STATE_ERROR,
            ):
                return self.snapshot()

            try:
                event = await self._qr.check_state()
            except Exception as exc:
                self._state = STATE_ERROR
                self._message = f"获取登录状态失败: {sanitize_error(exc)}"
                return self.snapshot()

            if event == QrCodeLoginEvents.DONE:
                cred = self._qr.get_credential()
                try:
                    self._credential_saver(cred)
                except Exception as exc:
                    self._state = STATE_ERROR
                    self._message = f"保存凭证失败: {sanitize_error(exc)}"
                    return self.snapshot()
                self._state = STATE_SUCCESS
                if getattr(cred, "ac_time_value", ""):
                    self._message = "登录成功，凭证已保存"
                else:
                    self._message = (
                        "登录成功，但未获取到自动刷新令牌，Cookie 过期后需重新登录"
                    )
            elif event == QrCodeLoginEvents.TIMEOUT:
                self._state = STATE_EXPIRED
                self._message = "二维码已过期，请刷新后重新扫码"
            elif event == QrCodeLoginEvents.CONF:
                self._state = STATE_CONFIRM
                self._message = "已扫码，请在手机上确认登录"
            else:
                self._state = STATE_WAITING
                self._message = "请使用哔哩哔哩 App 扫描二维码"
            return self.snapshot()


def create_app(session: WebLoginSession, on_success=None) -> web.Application:
    """创建 aiohttp 应用"""
    app = web.Application()
    success_notified = {"done": False}

    async def index(request):
        return web.Response(text=_LOGIN_PAGE, content_type="text/html", charset="utf-8")

    async def qr_png(request):
        png = session.qr_png
        if not png:
            return web.Response(status=404, text="QR code not ready")
        return web.Response(
            body=png,
            content_type="image/png",
            headers={"Cache-Control": "no-store"},
        )

    async def api_status(request):
        payload = await session.poll()
        if payload["state"] == STATE_SUCCESS and not success_notified["done"]:
            success_notified["done"] = True
            if on_success:
                on_success()
        return web.json_response(payload)

    async def api_refresh(request):
        try:
            payload = await session.refresh()
        except Exception:
            return web.json_response(session.snapshot(), status=502)
        return web.json_response(payload)

    app.router.add_get("/", index)
    app.router.add_get("/qr.png", qr_png)
    app.router.add_get("/api/status", api_status)
    app.router.add_post("/api/refresh", api_refresh)
    return app


async def run_server(port: int = 8765, open_browser: bool = True) -> int:
    import webbrowser

    session = WebLoginSession()
    loop = asyncio.get_running_loop()
    stop_event = asyncio.Event()
    scheduled = {"done": False}

    def handle_success():
        if scheduled["done"]:
            return
        scheduled["done"] = True
        print("登录成功，凭证已保存，服务即将退出...")
        loop.call_later(2.0, stop_event.set)

    app = create_app(session, on_success=handle_success)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", port)
    try:
        await site.start()
    except OSError as exc:
        await runner.cleanup()
        print(f"启动失败（端口 {port} 可能被占用）: {sanitize_error(exc)}")
        print(f"可尝试更换端口: uv run python web_login.py --port {port + 1}")
        return 1

    url = f"http://127.0.0.1:{port}/"
    print(f"登录页面: {url}")
    try:
        await session.refresh()
    except Exception as exc:
        print(f"生成二维码失败: {sanitize_error(exc)}")
        print("可在页面中点击“刷新二维码”重试")

    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass

    try:
        await stop_event.wait()
    finally:
        await runner.cleanup()
    return 0


def main(argv=None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="本地 Web 扫码登录 B 站")
    parser.add_argument("--port", type=int, default=8765, help="监听端口（默认 8765）")
    parser.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    args = parser.parse_args(argv)

    try:
        return asyncio.run(run_server(port=args.port, open_browser=not args.no_browser))
    except KeyboardInterrupt:
        print("\n已取消登录")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
