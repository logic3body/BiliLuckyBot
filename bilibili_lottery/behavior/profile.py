"""从账号历史、关注、收藏与配置构建兴趣画像"""

import re
import sqlite3
from collections import Counter
from datetime import datetime

from .. import paths as project_paths
from .errors import ApiLimitExceeded, CircuitBroken, sanitize_error
from .settings import (
    COLD_START_SIGNAL_THRESHOLD,
    FAVORITE_FOLDER_LIMIT,
    FAVORITE_ITEM_LIMIT,
    FOLLOWING_PAGE_SIZE,
    HISTORY_MAX_ITEMS,
    HISTORY_MAX_PAGES,
)
from .timeutil import to_db

TOKEN_RE = re.compile(r"[A-Za-z0-9_+#.-]{2,}|[\u4e00-\u9fff]{2,}")
STOPWORDS = {
    "视频", "分享", "一个", "这个", "我们", "你们", "自己", "什么", "怎么",
    "可以", "就是", "不是", "没有", "还是", "真的", "非常", "大家", "今天",
    "喜欢", "感觉", "觉得", "内容", "支持", "一下", "这个视频", "有点",
    "the", "and", "for", "with",
}

HISTORY_AUTHOR_WEIGHT = 0.35
FAVORITE_AUTHOR_WEIGHT = 0.20
FOLLOWING_AUTHOR_WEIGHT = 0.15
HISTORY_TID_WEIGHT = 0.55
FAVORITE_TID_WEIGHT = 0.30
HISTORY_KEYWORD_WEIGHT = 0.30
FAVORITE_KEYWORD_WEIGHT = 0.20
CONFIG_WEIGHT = 2.0


def _payload(value):
    """兼容 bilibili_api 已解包数据与带 data 外壳的响应"""
    if isinstance(value, dict):
        data = value.get("data")
        if isinstance(data, (dict, list)):
            return data
    return value if value is not None else {}


def extract_keywords(text: str) -> list[str]:
    """轻量提取关键词，不依赖外部分词模型"""
    result: list[str] = []
    seen: set[str] = set()
    for raw in TOKEN_RE.findall(str(text or "").lower()):
        token = raw.strip()
        if not token or token in STOPWORDS or token in seen:
            continue
        if token.isdigit():
            continue
        candidates = [token]
        if re.fullmatch(r"[\u4e00-\u9fff]+", token) and len(token) > 6:
            candidates = [
                token[index:index + 2]
                for index in range(len(token) - 1)
            ]
        for candidate in candidates:
            if (
                len(candidate) < 2
                or candidate in STOPWORDS
                or candidate in seen
            ):
                continue
            seen.add(candidate)
            result.append(candidate)
    return result


def _add_weight(container: Counter, key, amount: float) -> None:
    if key is None:
        return
    key_text = str(key).strip()
    if not key_text:
        return
    container[key_text] += float(amount)


def _normalize_weights(counter: Counter, limit: int = 80) -> dict[str, float]:
    items = sorted(
        counter.items(),
        key=lambda pair: (-pair[1], pair[0]),
    )[:limit]
    return {key: round(float(value), 4) for key, value in items}


def parse_history(response) -> list[dict]:
    data = _payload(response)
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        items = data.get("list") or data.get("items") or []
    else:
        items = []
    result = []
    for index, item in enumerate(items or []):
        if not isinstance(item, dict):
            continue
        history = item.get("history") if isinstance(item.get("history"), dict) else {}
        business = history.get("business") or item.get("business")
        if business not in (None, "", "archive"):
            continue
        bvid = history.get("bvid") or item.get("bvid") or ""
        aid = history.get("oid") or item.get("aid") or item.get("id")
        content_id = str(bvid or aid or "")
        if not content_id:
            continue
        title = str(item.get("title") or item.get("name") or "")
        tags = [
            tag.strip()
            for tag in str(item.get("tag_name") or "").replace("、", ",").replace(" ", ",").split(",")
            if tag.strip()
        ]
        result.append({
            "content_id": content_id,
            "bvid": str(bvid or ""),
            "aid": str(aid or ""),
            "title": title,
            "tags": tags,
            "tid": int(item.get("tid") or 0),
            "author_uid": str(item.get("author_mid") or item.get("mid") or ""),
            "author_name": str(item.get("author_name") or item.get("author") or ""),
            "view_at": int(item.get("view_at") or item.get("view_at") or 0),
            "index": index,
        })
    return result


def parse_followings(response) -> list[dict]:
    data = _payload(response)
    items = data.get("list") if isinstance(data, dict) else data
    result = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        uid = item.get("mid") or item.get("uid")
        if uid is None:
            continue
        result.append({
            "uid": str(uid),
            "name": str(item.get("uname") or item.get("name") or ""),
        })
    return result


def parse_favorite_folders(response) -> list[dict]:
    data = _payload(response)
    items = data.get("list") if isinstance(data, dict) else data
    result = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        folder_id = item.get("id") or item.get("fid") or item.get("media_id")
        if folder_id is None:
            continue
        result.append({
            "id": str(folder_id),
            "title": str(item.get("title") or item.get("name") or ""),
            "is_default": bool(item.get("default") or item.get("is_default")),
        })
    result.sort(key=lambda folder: (not folder["is_default"],))
    return result


def parse_favorite_content(response) -> list[dict]:
    data = _payload(response)
    items = data.get("medias") if isinstance(data, dict) else data
    if items is None and isinstance(data, dict):
        items = data.get("list") or []
    result = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        bvid = item.get("bvid") or ""
        aid = item.get("id") or item.get("aid")
        content_id = str(bvid or aid or "")
        if not content_id:
            continue
        upper = item.get("upper") if isinstance(item.get("upper"), dict) else {}
        tags = [
            tag.strip()
            for tag in str(item.get("tag") or "").replace(",", " ").split()
            if tag.strip()
        ]
        result.append({
            "content_id": content_id,
            "bvid": str(bvid or ""),
            "aid": str(aid or ""),
            "title": str(item.get("title") or ""),
            "tags": tags,
            "tid": int(item.get("tid") or 0),
            "author_uid": str(upper.get("mid") or item.get("mid") or ""),
            "author_name": str(upper.get("name") or item.get("author") or ""),
        })
    return result


def _discovered_source_uids() -> set[int]:
    state_db = project_paths.STATE_DB_FILE
    if not state_db.exists():
        return set()
    try:
        conn = sqlite3.connect(state_db, timeout=5)
        try:
            rows = conn.execute("SELECT uid FROM discovered_sources").fetchall()
        finally:
            conn.close()
        return {int(row[0]) for row in rows if str(row[0]).isdigit()}
    except (sqlite3.Error, ValueError, TypeError):
        return set()


def _base_profile(settings, now: datetime, self_uid: str) -> dict:
    excluded_uids = set(settings.exclude_ups)
    excluded_uids.update(settings.target_uids)
    excluded_uids.update(settings.flat_forward_uids)
    excluded_uids.update(_discovered_source_uids())
    if str(self_uid).isdigit():
        excluded_uids.add(int(self_uid))
    return {
        "generated_at": to_db(now),
        "self_uid": str(self_uid or ""),
        "signal_count": 0,
        "cold_start": True,
        "keywords": {},
        "tids": {},
        "preferred_ups": {},
        "following_uids": [],
        "excluded_uids": sorted(str(uid) for uid in excluded_uids),
        "exclude_keywords": list(settings.exclude_keywords),
        "config_keywords": list(settings.interest_keywords),
        "config_tids": sorted(int(tid) for tid in settings.interest_tids),
        "config_ups": sorted(int(uid) for uid in settings.interest_ups),
        "sources": {
            "history": {"ok": False, "count": 0, "error": "not_loaded"},
            "followings": {"ok": False, "count": 0, "error": "not_loaded"},
            "favorites": {"ok": False, "count": 0, "error": "not_loaded"},
        },
    }


def _apply_config_signals(profile: dict, settings) -> tuple[Counter, Counter, Counter]:
    keywords: Counter = Counter()
    tids: Counter = Counter()
    ups: Counter = Counter()
    for keyword in settings.interest_keywords:
        _add_weight(keywords, keyword, CONFIG_WEIGHT)
    for tid in settings.interest_tids:
        _add_weight(tids, str(tid), CONFIG_WEIGHT)
    for uid in settings.interest_ups:
        _add_weight(ups, str(uid), CONFIG_WEIGHT)
    return keywords, tids, ups


def _finalize_profile(
    profile: dict,
    keywords: Counter,
    tids: Counter,
    ups: Counter,
    history_ids: set[str],
    following_uids: set[int],
    favorite_ids: set[str],
    settings,
) -> dict:
    config_signal_count = (
        len(settings.interest_keywords)
        + len(settings.interest_tids)
        + len(settings.interest_ups)
    )
    signal_count = (
        len(history_ids)
        + len(following_uids)
        + len(favorite_ids)
        + config_signal_count
    )
    profile["signal_count"] = signal_count
    profile["cold_start"] = signal_count < COLD_START_SIGNAL_THRESHOLD
    profile["keywords"] = _normalize_weights(keywords)
    profile["tids"] = _normalize_weights(tids)
    profile["preferred_ups"] = _normalize_weights(ups)
    profile["following_uids"] = sorted(str(uid) for uid in following_uids)
    profile["sources"]["history"]["count"] = len(history_ids)
    profile["sources"]["followings"]["count"] = len(following_uids)
    profile["sources"]["favorites"]["count"] = len(favorite_ids)
    return profile


async def fetch_self_uid(client, request, fallback: str = "") -> str:
    """获取当前账号 UID，失败时回退到凭证中的 UID"""
    try:
        info = await request("获取用户信息失败", lambda: client.get_self_info())
        if isinstance(info, dict):
            uid = info.get("mid") or info.get("uid")
            if uid is not None:
                return str(uid)
    except (CircuitBroken, ApiLimitExceeded):
        raise
    except Exception:
        pass
    if not fallback:
        credential = getattr(client, "credential", None)
        fallback = str(getattr(credential, "dedeuserid", "") or "")
    return str(fallback or "")


async def build_profile(
    client,
    request,
    settings,
    now: datetime,
    self_uid: str = "",
) -> tuple[dict, bool]:
    """读取三类来源构建画像，返回 (画像, 是否全部来源失败)"""
    profile = _base_profile(settings, now, self_uid)
    keywords, tids, ups = _apply_config_signals(profile, settings)
    history_ids: set[str] = set()
    following_uids: set[int] = set()
    favorite_ids: set[str] = set()
    all_failed = True

    # 历史记录：最多 2 页、200 条
    history_count = 0
    history_error = ""
    history_ok = False
    for page in range(1, HISTORY_MAX_PAGES + 1):
        if history_count >= HISTORY_MAX_ITEMS:
            break
        try:
            response = await request(
                "获取历史记录失败",
                lambda page=page: client.get_self_history(
                    page_num=page, per_page_item=100
                ),
            )
        except (CircuitBroken, ApiLimitExceeded):
            raise
        except Exception as exc:
            history_error = sanitize_error(exc)
            break
        items = parse_history(response)
        history_ok = True
        if not items:
            break
        for item in items[: HISTORY_MAX_ITEMS - history_count]:
            history_count += 1
            history_ids.add(item["content_id"])
            decay = max(0.35, 1.0 - (history_count - 1) / 240.0)
            for keyword in extract_keywords(item["title"]):
                _add_weight(keywords, keyword, HISTORY_KEYWORD_WEIGHT * decay)
            for tag in item["tags"]:
                _add_weight(keywords, tag.lower(), HISTORY_KEYWORD_WEIGHT * decay)
            if item["tid"]:
                _add_weight(tids, str(item["tid"]), HISTORY_TID_WEIGHT * decay)
            if item["author_uid"]:
                _add_weight(ups, item["author_uid"], HISTORY_AUTHOR_WEIGHT * decay)
        if len(items) < 100:
            break
    profile["sources"]["history"] = {
        "ok": history_ok,
        "count": len(history_ids),
        "error": history_error,
    }
    if history_ok:
        all_failed = False

    # 关注列表：1 页最多 100 个
    follow_error = ""
    follow_ok = False
    try:
        response = await request(
            "获取关注列表失败",
            lambda: client.get_user_followings(
                int(self_uid) if str(self_uid).isdigit() else 0,
                page=1,
                page_size=FOLLOWING_PAGE_SIZE,
            ),
        )
        followings = parse_followings(response)
        follow_ok = True
        for following in followings[:FOLLOWING_PAGE_SIZE]:
            uid = following["uid"]
            if str(uid).isdigit():
                following_uids.add(int(uid))
            _add_weight(ups, uid, FOLLOWING_AUTHOR_WEIGHT)
    except (CircuitBroken, ApiLimitExceeded):
        raise
    except Exception as exc:
        follow_error = sanitize_error(exc)
    profile["sources"]["followings"] = {
        "ok": follow_ok,
        "count": len(following_uids),
        "error": follow_error,
    }
    if follow_ok:
        all_failed = False

    # 收藏夹：最多 2 个收藏夹、合计 50 条
    favorite_error = ""
    favorite_ok = False
    favorite_any_success = False
    try:
        folders_response = await request(
            "获取收藏夹列表失败",
            lambda: client.get_video_favorite_folders(
                int(self_uid) if str(self_uid).isdigit() else 0
            ),
        )
        folders = parse_favorite_folders(folders_response)
        favorite_ok = True
        favorite_any_success = True
        remaining = FAVORITE_ITEM_LIMIT
        for folder in folders[:FAVORITE_FOLDER_LIMIT]:
            for page in range(1, 4):
                if remaining <= 0:
                    break
                try:
                    content_response = await request(
                        "获取收藏夹内容失败",
                        lambda folder=folder, page=page: client.get_video_favorite_content(
                            int(folder["id"]), page=page
                        ),
                    )
                except (CircuitBroken, ApiLimitExceeded):
                    raise
                except Exception as exc:
                    favorite_error = sanitize_error(exc)
                    favorite_ok = False
                    break
                items = parse_favorite_content(content_response)
                favorite_any_success = True
                if not items:
                    break
                for item in items[:remaining]:
                    remaining -= 1
                    favorite_ids.add(item["content_id"])
                    decay = max(0.4, 1.0 - len(favorite_ids) / 120.0)
                    for keyword in extract_keywords(item["title"]):
                        _add_weight(keywords, keyword, FAVORITE_KEYWORD_WEIGHT * decay)
                    for tag in item["tags"]:
                        _add_weight(keywords, tag.lower(), FAVORITE_KEYWORD_WEIGHT * decay)
                    if item["tid"]:
                        _add_weight(tids, str(item["tid"]), FAVORITE_TID_WEIGHT * decay)
                    if item["author_uid"]:
                        _add_weight(ups, item["author_uid"], FAVORITE_AUTHOR_WEIGHT * decay)
                if len(items) < 20:
                    break
    except (CircuitBroken, ApiLimitExceeded):
        raise
    except Exception as exc:
        favorite_error = sanitize_error(exc)
    profile["sources"]["favorites"] = {
        "ok": favorite_ok,
        "count": len(favorite_ids),
        "error": favorite_error,
    }
    if favorite_any_success:
        all_failed = False

    profile = _finalize_profile(
        profile,
        keywords,
        tids,
        ups,
        history_ids,
        following_uids,
        favorite_ids,
        settings,
    )
    return profile, all_failed


class ProfileService:
    """每天首次会话刷新一次画像，失败时沿用上一份快照"""

    def __init__(self, repo, settings, client, request, self_uid: str = ""):
        self.repo = repo
        self.settings = settings
        self.client = client
        self.request = request
        self.self_uid = self_uid

    async def ensure_profile(self, snapshot_date: str, now: datetime):
        existing = self.repo.get_profile_for_date(snapshot_date)
        if existing is not None:
            return existing, False

        previous = self.repo.get_latest_profile()
        uid = self.self_uid
        if not uid:
            fallback = str(
                getattr(getattr(self.client, "credential", None), "dedeuserid", "")
                or ""
            )
            uid = await fetch_self_uid(self.client, self.request, fallback)
            self.self_uid = uid

        profile, all_failed = await build_profile(
            self.client,
            self.request,
            self.settings,
            now,
            self_uid=uid,
        )
        if all_failed and previous is not None:
            profile = dict(previous)
            profile["reused_previous"] = True
        profile["snapshot_date"] = snapshot_date
        self.repo.save_profile(snapshot_date, profile, now)
        return profile, True
