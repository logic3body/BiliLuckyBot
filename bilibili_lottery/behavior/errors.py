"""行为模块异常分类与脱敏"""

import asyncio
import re

import aiohttp


class BehaviorError(RuntimeError):
    """行为模块基础异常"""


class CircuitBroken(BehaviorError):
    """触发熔断，应结束当前会话"""

    def __init__(self, breaker_type: str, reason: str = "", cause_kind: str | None = None):
        self.breaker_type = breaker_type
        self.reason = reason
        self.cause_kind = cause_kind or breaker_type
        super().__init__(f"熔断: {breaker_type} {reason}".strip())


class ApiLimitExceeded(BehaviorError):
    """达到每日或单会话 API 调用上限"""


class SessionLocked(BehaviorError):
    """会话因运行锁冲突无法启动"""


def sanitize_error(exc) -> str:
    """生成不含凭证的简短错误摘要"""
    text = str(exc).replace("\n", " ").strip()
    text = re.sub(
        r"(?i)(sessdata|bili_jct|csrf|token|cookie|dedeuserid)\s*[=:]\s*[^\s,;]+",
        r"\1=***",
        text,
    )
    return text[:120]


def classify_error(exc) -> str:
    """将异常分类为 auth/risk/unknown/general"""
    if isinstance(exc, CircuitBroken):
        return exc.breaker_type
    name = type(exc).__name__.lower()
    text = f"{name} {exc}".lower()

    auth_markers = (
        "credentialno", "no_sessdata", "no_bili_jct", "no_dedeuserid",
        "账号未登录", "未登录", "登录失效", "登录已失效", "cookie已失效",
        "cookie 已失效", "csrf", "sessdata", "bili_jct", "dedeuserid",
        "invalid credential", "not login", "-101", "-111", "凭证",
    )
    if any(marker in text for marker in auth_markers):
        return "auth"

    risk_markers = (
        "412", "429", "-352", "-412", "-509", "-799", "风控", "限流",
        "请求过于频繁", "访问过于频繁", "操作频繁", "too many requests",
        "rate limit", "risk control", "captcha",
    )
    if any(marker in text for marker in risk_markers):
        return "risk"

    if isinstance(exc, (TimeoutError, asyncio.TimeoutError, ConnectionError, OSError)):
        return "unknown"
    if isinstance(exc, aiohttp.ClientError):
        return "unknown"

    unknown_markers = (
        "timeout", "timed out", "connection", "network", "disconnected",
        "broken pipe", "remotedisconnected", "server disconnected",
    )
    if any(marker in text for marker in unknown_markers):
        return "unknown"
    return "general"
