"""行为模块配置与默认约束"""

from dataclasses import dataclass, field
from typing import Any

DEFAULT_ACTIONS: tuple[str, ...] = (
    "like", "coin", "favorite", "comment", "repost", "follow"
)
ACTION_KEYS: tuple[str, ...] = (
    "view", "like", "coin", "favorite", "comment", "repost", "follow"
)

DEFAULT_REPOST_DAILY = 2

DEFAULT_DAILY_LIMITS = {
    "view": 40,
    "like": 12,
    "coin": 3,
    "favorite": 3,
    "comment": 2,
    "repost": 3,
    "follow": 1,
}

TARGET_RANGES = {
    "view": (20, 40),
    "like": (5, 12),
    "coin": (1, 3),
    "favorite": (1, 3),
    "comment": (0, 2),
    "repost": (1, 3),
    "follow": (0, 1),
}

DEFAULT_EXCLUDE_KEYWORDS: tuple[str, ...] = (
    "抽奖", "开奖", "福利", "转发", "中奖"
)

ACTIVE_START_MINUTES = 8 * 60
ACTIVE_END_MINUTES = 23 * 60 + 30
FIXED_TASK_MINUTES = (9 * 60, 10 * 60, 12 * 60, 14 * 60 + 50, 21 * 60)
BLACKOUT_MINUTES = 25
MIN_SESSION_GAP_MINUTES = 90
SESSION_GRACE_MINUTES = 15
STALE_RUNNING_MINUTES = 30
SESSION_MIN_MINUTES = 8
SESSION_MAX_MINUTES = 20
SESSION_COUNT_CHOICES = (2, 3, 4)
SEGMENT_WEIGHTS = (
    (8 * 60, 12 * 60, 2),
    (12 * 60, 18 * 60, 3),
    (18 * 60, 23 * 60 + 30, 4),
)

DAILY_API_LIMIT = 120
SESSION_API_LIMIT = 60
API_MIN_INTERVAL_SECONDS = 1.5
MAX_SEARCHES_PER_DAY = 2
CONTENT_POOL_LIMIT = 300
PROFILE_SNAPSHOT_LIMIT = 7
DETAIL_FETCH_LIMIT = 10
CONTENT_RETENTION_DAYS = 30
SESSION_DETAIL_RETENTION_DAYS = 90
HISTORY_MAX_PAGES = 2
HISTORY_MAX_ITEMS = 200
FOLLOWING_PAGE_SIZE = 100
FAVORITE_FOLDER_LIMIT = 2
FAVORITE_ITEM_LIMIT = 50
REFRESH_LOW_WATER = 15
COLD_START_SIGNAL_THRESHOLD = 10


def _parse_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _as_list(value: Any) -> list:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return list(value)
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return [value]


def _as_keywords(value: Any) -> list[str]:
    result = []
    for item in _as_list(value):
        text = str(item).strip()
        if text and text not in result:
            result.append(text)
    return result


def _as_int_set(value: Any) -> set[int]:
    result = set()
    for item in _as_list(value):
        try:
            result.add(int(item))
        except (TypeError, ValueError):
            continue
    return result


def _parse_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


@dataclass
class BehaviorSettings:
    enabled: bool = True
    interest_keywords: list[str] = field(default_factory=list)
    interest_tids: set[int] = field(default_factory=set)
    interest_ups: set[int] = field(default_factory=set)
    exclude_keywords: list[str] = field(
        default_factory=lambda: list(DEFAULT_EXCLUDE_KEYWORDS)
    )
    exclude_ups: set[int] = field(default_factory=set)
    target_uids: set[int] = field(default_factory=set)
    flat_forward_uids: set[int] = field(default_factory=set)
    actions: set[str] = field(default_factory=lambda: set(DEFAULT_ACTIONS))
    daily_limits: dict[str, int] = field(
        default_factory=lambda: dict(DEFAULT_DAILY_LIMITS)
    )
    repost_daily: int = DEFAULT_REPOST_DAILY
    min_coin_reserve: int = 10
    watch_history: bool = True
    dry_run: bool = False


def load_settings(config=None, env=None) -> BehaviorSettings:
    """从 config.py 与环境变量构建行为设置"""
    if config is None:
        try:
            from ..config_loader import load_config

            config = load_config()
        except ModuleNotFoundError:
            config = None

    env = env if env is not None else __import__("os").environ
    disabled = {
        name.strip()
        for name in str(env.get("BILI_DISABLE_JOBS", "")).split(",")
        if name.strip()
    }
    enabled = _parse_bool(getattr(config, "BEHAVIOR_ENABLED", True), True)
    if "random-interact" in disabled or "account-behavior" in disabled:
        enabled = False

    configured_actions = getattr(config, "BEHAVIOR_ACTIONS", None)
    if configured_actions is None:
        actions = set(DEFAULT_ACTIONS)
    else:
        actions = {
            str(item).strip()
            for item in _as_list(configured_actions)
            if str(item).strip() in DEFAULT_ACTIONS
        }

    limits = dict(DEFAULT_DAILY_LIMITS)
    configured_limits = getattr(config, "BEHAVIOR_DAILY_LIMITS", None)
    if isinstance(configured_limits, dict):
        for key, value in configured_limits.items():
            if key not in DEFAULT_DAILY_LIMITS:
                continue
            parsed = max(0, _parse_int(value, DEFAULT_DAILY_LIMITS[key]))
            limits[key] = min(parsed, DEFAULT_DAILY_LIMITS[key])

    exclude_keywords: list[str] = [str(item) for item in DEFAULT_EXCLUDE_KEYWORDS]
    for keyword in _as_keywords(
        getattr(config, "BEHAVIOR_EXCLUDE_KEYWORDS", None)
    ):
        if keyword not in exclude_keywords:
            exclude_keywords.append(keyword)

    exclude_ups = _as_int_set(getattr(config, "BEHAVIOR_EXCLUDE_UPS", None))
    exclude_ups.update(_as_int_set(getattr(config, "EXCLUDE_UIDS", None)))

    target_uids = _as_int_set(getattr(config, "TARGET_UIDS", None))
    target_uid = getattr(config, "TARGET_UID", None)
    if target_uid is not None:
        target_uids.update(_as_int_set([target_uid]))
    flat_forward_uids = _as_int_set(getattr(config, "FLAT_FORWARD_UIDS", None))

    reserve = max(
        0,
        _parse_int(getattr(config, "BEHAVIOR_MIN_COIN_RESERVE", 10), 10),
    )
    repost_daily = max(
        0,
        _parse_int(
            getattr(config, "BEHAVIOR_REPOST_DAILY", DEFAULT_REPOST_DAILY),
            DEFAULT_REPOST_DAILY,
        ),
    )
    repost_daily = min(repost_daily, limits["repost"])

    return BehaviorSettings(
        enabled=enabled,
        interest_keywords=_as_keywords(
            getattr(config, "BEHAVIOR_INTEREST_KEYWORDS", None)
        ),
        interest_tids=_as_int_set(getattr(config, "BEHAVIOR_INTEREST_TIDS", None)),
        interest_ups=_as_int_set(getattr(config, "BEHAVIOR_INTEREST_UPS", None)),
        exclude_keywords=exclude_keywords,
        exclude_ups=exclude_ups,
        target_uids=target_uids,
        flat_forward_uids=flat_forward_uids,
        actions=actions,
        daily_limits=limits,
        repost_daily=repost_daily,
        min_coin_reserve=reserve,
        watch_history=_parse_bool(
            getattr(config, "BEHAVIOR_WATCH_HISTORY", True), True
        ),
        dry_run=_parse_bool(env.get("BILI_BEHAVIOR_DRY_RUN", ""), False),
    )


def action_effective_limit(
    action: str,
    settings: BehaviorSettings,
    cold_start: bool = False,
) -> int:
    """计算动作在当前模式下的实际每日上限"""
    if action not in settings.daily_limits:
        return 0
    limit = settings.daily_limits[action]
    if action != "view" and action not in settings.actions:
        return 0
    if cold_start and action not in ("view", "like"):
        return 0
    return limit


def effective_targets(
    targets: dict[str, int],
    settings: BehaviorSettings,
    cold_start: bool = False,
) -> dict[str, int]:
    """按配置开关与冷启动限制裁剪每日目标"""
    result = {}
    for key in ACTION_KEYS:
        target = max(0, int(targets.get(key, 0)))
        limit = action_effective_limit(key, settings, cold_start)
        result[key] = min(target, limit)
    return result
