"""B 站 Cookie 自动刷新

使用服务端返回的时间戳生成 correspondPath，避免本机时钟偏差导致
刷新 CSRF 请求返回 404；刷新成功后按要求使用旧 refresh_token 确认。
"""

import binascii
import re
import time
import uuid

import aiohttp
from Cryptodome.Cipher import PKCS1_OAEP
from Cryptodome.Hash import SHA256
from Cryptodome.PublicKey import RSA
from bilibili_api import Credential

BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/125.0.0.0 Safari/537.36"
)
COOKIE_INFO_URL = "https://passport.bilibili.com/x/passport-login/web/cookie/info"
CORRESPOND_URL = "https://www.bilibili.com/correspond/1/{correspond_path}"
REFRESH_URL = "https://passport.bilibili.com/x/passport-login/web/cookie/refresh"
CONFIRM_URL = "https://passport.bilibili.com/x/passport-login/web/confirm/refresh"
CORRESPOND_PUBLIC_KEY = """\
-----BEGIN PUBLIC KEY-----
MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDLgd2OAkcGVtoE3ThUREbio0Eg
Uc/prcajMKXvkCKFCWhJYJcLkcM2DKKcSeFpD/j6Boy538YXnR6VhcuUJOhH2x71
nzPjfdTcqMz7djHum0qSZA0AyCBDABUqCrfNgCiJ00Ra7GmRj+YCK1NJEuewlb40
JNrRuoEUXpabUzGB8QIDAQAB
-----END PUBLIC KEY-----"""
_TIMEOUT = aiohttp.ClientTimeout(total=15)


def correspond_path(timestamp_ms: int) -> str:
    """按服务端毫秒时间戳生成 correspondPath"""
    key = RSA.importKey(CORRESPOND_PUBLIC_KEY)
    cipher = PKCS1_OAEP.new(key, SHA256)
    encrypted = cipher.encrypt(f"refresh_{int(timestamp_ms)}".encode())
    return binascii.b2a_hex(encrypted).decode()


def _parse_set_cookie_headers(headers) -> dict:
    cookies = {}
    for raw in headers:
        pair = raw.split(";", 1)[0]
        if "=" not in pair:
            continue
        name, value = pair.split("=", 1)
        cookies[name.strip()] = value.strip()
    return cookies


def _cookie_header(credential: Credential, random_buvid3: bool = False) -> str:
    cookies = {
        key: value
        for key, value in credential.get_cookies().items()
        if value
    }
    if random_buvid3:
        cookies["buvid3"] = str(uuid.uuid1())
    return "; ".join(f"{key}={value}" for key, value in cookies.items())


def _headers(credential: Credential, random_buvid3: bool = False) -> dict:
    return {
        "User-Agent": BROWSER_UA,
        "Referer": "https://www.bilibili.com/",
        "Cookie": _cookie_header(credential, random_buvid3=random_buvid3),
    }


def _raise_for_payload(payload: dict, action: str):
    if not isinstance(payload, dict):
        raise RuntimeError(f"{action}失败: 响应格式异常")
    if payload.get("code") != 0:
        message = payload.get("message") or "未知错误"
        raise RuntimeError(f"{action}失败: {message} (code={payload.get('code')})")


def _timestamp_ms(info: dict | None) -> int:
    if info:
        try:
            timestamp = int(info.get("timestamp") or 0)
        except (TypeError, ValueError):
            timestamp = 0
        if timestamp > 0:
            return timestamp
    return int(time.time() * 1000)


async def fetch_cookie_info(credential: Credential) -> dict:
    """查询当前 Cookie 是否需要刷新及服务端时间戳"""
    async with aiohttp.ClientSession(timeout=_TIMEOUT) as session:
        async with session.get(
            COOKIE_INFO_URL, headers=_headers(credential)
        ) as response:
            if response.status != 200:
                raise RuntimeError(f"检查 Cookie 状态失败: HTTP {response.status}")
            payload = await response.json(content_type=None)
    _raise_for_payload(payload, "检查 Cookie 状态")
    data = payload.get("data")
    return data if isinstance(data, dict) else {}


async def fetch_refresh_csrf(credential: Credential, timestamp_ms: int) -> str:
    """使用服务端时间戳获取刷新 CSRF"""
    path = correspond_path(timestamp_ms)
    url = CORRESPOND_URL.format(correspond_path=path)
    async with aiohttp.ClientSession(timeout=_TIMEOUT) as session:
        async with session.get(
            url, headers=_headers(credential, random_buvid3=True)
        ) as response:
            if response.status == 404:
                raise RuntimeError("correspondPath 过期或错误")
            if response.status != 200:
                raise RuntimeError(f"获取刷新 CSRF 失败: HTTP {response.status}")
            text = await response.text()
    match = re.search(r'<div id="1-name">(.+?)</div>', text)
    if not match:
        raise RuntimeError("获取刷新 CSRF 失败: 响应中缺少 csrf")
    return match.group(1).strip()


async def refresh_cookies(
    credential: Credential, refresh_csrf: str
) -> Credential:
    """提交刷新请求并构造新凭证（尚未确认）"""
    data = {
        "csrf": credential.bili_jct,
        "refresh_csrf": refresh_csrf,
        "refresh_token": credential.ac_time_value,
        "source": "main_web",
    }
    async with aiohttp.ClientSession(timeout=_TIMEOUT) as session:
        async with session.post(
            REFRESH_URL,
            data=data,
            headers=_headers(credential, random_buvid3=True),
        ) as response:
            if response.status != 200:
                raise RuntimeError(f"刷新 Cookie 失败: HTTP {response.status}")
            set_cookies = response.headers.getall("Set-Cookie", [])
            payload = await response.json(content_type=None)
    _raise_for_payload(payload, "刷新 Cookie")

    cookies = _parse_set_cookie_headers(set_cookies)
    data = payload.get("data")
    refresh_token = (
        (data.get("refresh_token") if isinstance(data, dict) else "")
        or cookies.get("ac_time_value", "")
    )
    sessdata = cookies.get("SESSDATA", "")
    bili_jct = cookies.get("bili_jct", "")
    dedeuserid = cookies.get("DedeUserID", "")
    if not sessdata or not bili_jct or not refresh_token:
        raise RuntimeError("刷新 Cookie 失败: 响应缺少必要凭证字段")
    return Credential(
        sessdata=sessdata,
        bili_jct=bili_jct,
        dedeuserid=dedeuserid or credential.dedeuserid,
        buvid3=credential.buvid3,
        buvid4=credential.buvid4,
        ac_time_value=refresh_token,
    )


async def confirm_refresh(refresh_token: str, new_credential: Credential):
    """使用旧 refresh_token 确认刷新"""
    data = {
        "csrf": new_credential.bili_jct,
        "refresh_token": refresh_token,
    }
    async with aiohttp.ClientSession(timeout=_TIMEOUT) as session:
        async with session.post(
            CONFIRM_URL,
            data=data,
            headers=_headers(new_credential),
        ) as response:
            if response.status != 200:
                raise RuntimeError(f"确认 Cookie 刷新失败: HTTP {response.status}")
            payload = await response.json(content_type=None)
    _raise_for_payload(payload, "确认 Cookie 刷新")


async def refresh_credential(
    credential: Credential, force: bool = False
) -> bool:
    """按需刷新凭证；force=True 时用于 Cookie 已失效的紧急刷新"""
    if not credential.ac_time_value or not credential.bili_jct:
        raise RuntimeError("缺少 ac_time_value 或 bili_jct，无法自动刷新")

    info = None
    if not force:
        info = await fetch_cookie_info(credential)
        if not info.get("refresh"):
            return False
    else:
        try:
            info = await fetch_cookie_info(credential)
        except Exception:
            info = None

    timestamp_ms = _timestamp_ms(info)
    refresh_csrf = await fetch_refresh_csrf(credential, timestamp_ms)
    new_credential = await refresh_cookies(credential, refresh_csrf)
    await confirm_refresh(credential.ac_time_value, new_credential)

    credential.sessdata = new_credential.sessdata
    credential.bili_jct = new_credential.bili_jct
    credential.dedeuserid = new_credential.dedeuserid
    credential.ac_time_value = new_credential.ac_time_value
    return True
