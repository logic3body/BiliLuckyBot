"""B 站扫码登录核心逻辑

兼容 2026+ 的 crossDomain 票据流程：扫码成功后
`data.url` 不再携带 Cookie，而是需要跟随 crossDomain 链接，
从响应头 Set-Cookie 中提取登录 Cookie。
"""

import io
import urllib.parse

import aiohttp
import qrcode
from bilibili_api import Credential
from bilibili_api.login_v2 import QrCodeLoginEvents
from bilibili_api.utils.network import Api, get_buvid
from bilibili_api.utils.utils import get_api

LOGIN_API = get_api("login")
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/125.0.0.0 Safari/537.36"
)


def parse_qr_events(events: dict) -> QrCodeLoginEvents:
    """解析轮询响应中的扫码状态"""
    code = events.get("code")
    if code == 86101:
        return QrCodeLoginEvents.SCAN
    if code == 86090:
        return QrCodeLoginEvents.CONF
    if code == 86038:
        return QrCodeLoginEvents.TIMEOUT
    return QrCodeLoginEvents.DONE


def parse_set_cookie_headers(headers) -> dict:
    """从多个 Set-Cookie 头中提取 name=value"""
    cookies = {}
    for raw in headers:
        pair = raw.split(";", 1)[0]
        if "=" not in pair:
            continue
        name, value = pair.split("=", 1)
        cookies[name.strip()] = value.strip()
    return cookies


def extract_refresh_token(events: dict) -> str:
    """从登录轮询响应或其凭证 URL 中提取 refresh_token"""
    events = events or {}
    for key in ("refresh_token", "ac_time_value"):
        value = events.get(key)
        if value:
            return str(value).strip()
    data = events.get("data")
    if isinstance(data, dict):
        for key in ("refresh_token", "ac_time_value"):
            value = data.get(key)
            if value:
                return str(value).strip()
    url = events.get("url", "") or ""
    if url:
        query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        for key in ("refresh_token", "ac_time_value"):
            value = (query.get(key) or [""])[0]
            if value:
                return value.strip()
    return ""


def credential_from_query_url(url: str, ac_time_value: str = "") -> Credential:
    """旧格式：Cookie 在登录成功 URL 的查询参数中"""
    query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    get = lambda key: (query.get(key) or [""])[0]
    return Credential(
        sessdata=get("SESSDATA"),
        bili_jct=get("bili_jct"),
        dedeuserid=get("DedeUserID"),
        ac_time_value=(
            ac_time_value or get("ac_time_value") or get("refresh_token")
        ),
    )


def credential_from_cookies(cookies: dict, ac_time_value: str = "") -> Credential:
    """从 Cookie 字典构建 Credential"""
    return Credential(
        sessdata=cookies.get("SESSDATA", ""),
        bili_jct=cookies.get("bili_jct", ""),
        dedeuserid=cookies.get("DedeUserID", ""),
        buvid3=cookies.get("buvid3", ""),
        buvid4=cookies.get("buvid4", ""),
        ac_time_value=(
            ac_time_value
            or cookies.get("ac_time_value", "")
            or cookies.get("refresh_token", "")
        ),
    )


def make_qr_png(url: str) -> bytes:
    """把登录链接编码为 PNG 格式二维码"""
    qr = qrcode.QRCode(box_size=10, border=2)
    qr.add_data(url)
    qr.make(fit=True)
    image = qr.make_image()
    buffer = io.BytesIO()
    image.save(buffer)
    return buffer.getvalue()


async def fetch_crossdomain_cookies(url: str) -> dict:
    """跟随 crossDomain 票据链接，从 Set-Cookie 响应头提取 Cookie"""
    headers = {
        "User-Agent": BROWSER_UA,
        "Referer": "https://passport.bilibili.com/",
    }
    async with aiohttp.ClientSession() as session:
        async with session.get(url, headers=headers, allow_redirects=False) as resp:
            return parse_set_cookie_headers(resp.headers.getall("Set-Cookie", []))


async def _fetch_new_qr() -> dict:
    api = LOGIN_API["qrcode"]["web"]["get_qrcode_and_token"]
    return await Api(credential=Credential(), **api).result


async def _poll_events(qrcode_key: str) -> dict:
    api = LOGIN_API["qrcode"]["web"]["get_events"]
    return await Api(credential=Credential(), **api).update_params(
        qrcode_key=qrcode_key, source="main-fe-header"
    ).result


async def _validate_credential(cred: Credential) -> bool:
    return await cred.check_valid()


class QrLoginSession:
    """一次扫码登录会话（生成二维码、轮询状态、解析凭证）"""

    def __init__(self, credential_validator=None):
        self._credential_validator = credential_validator or _validate_credential
        self._qrcode_key = ""
        self._login_url = ""
        self._qr_png = b""
        self._credential = None

    def get_login_url(self) -> str:
        return self._login_url

    def get_qrcode_png(self) -> bytes:
        return self._qr_png

    def get_credential(self) -> Credential:
        if self._credential is None:
            raise RuntimeError("尚未完成登录")
        return self._credential

    async def generate_qrcode(self):
        """申请新的登录二维码"""
        result = await _fetch_new_qr()
        self._login_url = result.get("url", "")
        self._qrcode_key = result.get("qrcode_key", "")
        if not self._login_url or not self._qrcode_key:
            raise RuntimeError("获取二维码响应缺少必要字段")
        self._qr_png = make_qr_png(self._login_url)
        self._credential = None

    async def check_state(self) -> QrCodeLoginEvents:
        """轮询扫码状态；成功时解析并校验凭证"""
        if not self._qrcode_key:
            raise RuntimeError("二维码尚未生成")
        if self._credential is not None:
            return QrCodeLoginEvents.DONE

        events = await _poll_events(self._qrcode_key) or {}
        state = parse_qr_events(events)
        if state != QrCodeLoginEvents.DONE:
            return state

        self._credential = await self._resolve_credential(events)
        return QrCodeLoginEvents.DONE

    async def _resolve_credential(self, events: dict) -> Credential:
        url = events.get("url", "") or ""
        ac_time_value = extract_refresh_token(events)

        if "SESSDATA=" in url:
            credential = credential_from_query_url(url, ac_time_value)
        elif url:
            cookies = await fetch_crossdomain_cookies(url)
            credential = credential_from_cookies(cookies, ac_time_value)
        else:
            raise RuntimeError("登录响应缺少凭证地址")

        if not credential.sessdata or not credential.bili_jct:
            raise RuntimeError("登录成功但未获取到有效 Cookie，请重新扫码")

        if not credential.buvid3 or not credential.buvid4:
            try:
                buvid3, buvid4 = await get_buvid()
                credential.buvid3 = credential.buvid3 or buvid3
                credential.buvid4 = credential.buvid4 or buvid4
            except Exception:
                pass

        if not await self._credential_validator(credential):
            raise RuntimeError("登录凭证校验失败，请重新扫码")

        return credential
