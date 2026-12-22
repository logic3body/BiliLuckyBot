"""日志与状态信息中的凭证脱敏工具"""

from __future__ import annotations

import re

_SENSITIVE_KEYS = (
    r"sessdata|bili_jct|csrf|refresh_token|ac_time_value|dedeuserid|"
    r"cookie|serverchan_sckey|sckey|access_token|token"
)
_ASSIGNMENT_RE = re.compile(
    rf"""(?ix)
    (["']?(?:{_SENSITIVE_KEYS})["']?\s*[:=]\s*["']?)
    ([^\s,;'"&}}\]\)]+)
    """
)
_SCT_RE = re.compile(r"\bSCT\d+T[A-Za-z0-9]{6,}\b")


def _mask_assignment(match: re.Match) -> str:
    return f"{match.group(1)}***"


def sanitize_text(value, limit: int = 160) -> str:
    """脱敏文本中的常见凭证字段并限制长度"""
    if value is None:
        return ""
    text = re.sub(r"\s+", " ", str(value)).strip()
    if not text:
        return ""
    text = _ASSIGNMENT_RE.sub(_mask_assignment, text)
    text = _SCT_RE.sub("SCT***", text)
    if limit and len(text) > limit:
        text = text[: max(0, limit - 3)].rstrip() + "..."
    return text


def sanitize_error(exc: BaseException, limit: int = 120) -> str:
    """生成不含凭证的简短异常摘要"""
    text = sanitize_text(exc, limit=limit)
    return text or type(exc).__name__
