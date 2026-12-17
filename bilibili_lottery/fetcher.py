"""动态获取兼容层；实现已拆分到 bili_client 与 sources"""

from .bili_client import BiliClient, get_hot_dynamics
from .paths import CLASSIFIED_DIR, DYNAMICS_DIR, LATEST_FILE
from .sources import (
    LOTTERY_DETECT_KEYWORDS,
    extract_author_from_feed_item,
    extract_author_uid_from_dynamic_info,
    extract_dynamic_content,
    extract_text_from_feed_item,
    fetch_follow_lotteries as _fetch_follow_lotteries,
    fetch_own_dynamics as _fetch_own_dynamics,
    fetch_up_dynamics as _fetch_up_dynamics,
    get_dynamic_author_uid as _get_dynamic_author_uid,
    get_dynamic_content as _get_dynamic_content,
    get_publish_timestamp,
    is_lottery_text,
)


def _as_client(value, retry: int = 3) -> BiliClient:
    if isinstance(value, BiliClient):
        return value
    return BiliClient(value, max_retries=retry)


def set_proxy(proxy: str = ""):
    """设置代理（预留接口）"""
    pass


async def fetch_up_dynamics(
    uid: int,
    credential,
    limit: int = 20,
    retry: int = 3,
    max_age_hours: int = 168,
    skip_ids: set | None = None,
):
    return await _fetch_up_dynamics(
        uid,
        _as_client(credential, retry),
        limit=limit,
        max_age_hours=max_age_hours,
        skip_ids=skip_ids,
    )


async def get_dynamic_content(dynamic_id: str, credential, retry: int = 3) -> str:
    return await _get_dynamic_content(dynamic_id, _as_client(credential, retry))


async def get_dynamic_author_uid(dynamic_id: str, credential, retry: int = 3) -> int:
    return await _get_dynamic_author_uid(dynamic_id, _as_client(credential, retry))


async def fetch_follow_lotteries(
    credential,
    limit: int = 200,
    retry: int = 3,
    skip_ids: set | None = None,
    exclude_uids: set | None = None,
) -> list:
    return await _fetch_follow_lotteries(
        _as_client(credential, retry),
        limit=limit,
        skip_ids=skip_ids,
        exclude_uids=exclude_uids,
    )


async def fetch_own_dynamics(
    uid: int,
    credential,
    days: int = 30,
    retry: int = 3,
) -> list:
    return await _fetch_own_dynamics(uid, _as_client(credential, retry), days=days)
