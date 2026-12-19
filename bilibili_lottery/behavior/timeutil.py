"""行为模块统一使用 Asia/Shanghai 本地时间"""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

SHANGHAI = ZoneInfo("Asia/Shanghai")


def to_local_naive(value: datetime) -> datetime:
    """将时间转换为上海时区的 naive datetime"""
    if value.tzinfo is not None:
        return value.astimezone(SHANGHAI).replace(tzinfo=None)
    return value


def local_now(clock=None) -> datetime:
    """获取当前上海本地时间，支持注入时钟"""
    if clock is not None:
        return to_local_naive(clock())
    return datetime.now(SHANGHAI).replace(tzinfo=None)


def to_db(value: datetime) -> str:
    """序列化为数据库使用的 ISO 时间字符串"""
    return to_local_naive(value).replace(microsecond=0).isoformat(timespec="seconds")


def from_db(value: str) -> datetime:
    """解析数据库中的本地时间字符串"""
    return datetime.fromisoformat(value)


def date_str(value: datetime) -> str:
    return to_local_naive(value).strftime("%Y-%m-%d")


def next_midnight(value: datetime) -> datetime:
    value = to_local_naive(value)
    return (value + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
