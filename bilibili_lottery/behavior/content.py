"""候选内容聚合、过滤、评分与多样性抽样"""

import html
import math
import re
from datetime import datetime

from .errors import ApiLimitExceeded, CircuitBroken, sanitize_error
from .settings import (
    CONTENT_POOL_LIMIT,
    DETAIL_FETCH_LIMIT,
    MAX_SEARCHES_PER_DAY,
    REFRESH_LOW_WATER,
)
from .timeutil import SHANGHAI

HTML_TAG_RE = re.compile(r"<[^>]+>")
MAX_DYNAMIC_POOL = 30
SOURCE_PRIOR = {
    "homepage": 0.30,
    "follow": 0.60,
    "search": 0.50,
    "hot": 0.10,
}


def _unwrap(value):
    if isinstance(value, dict):
        data = value.get("data")
        if isinstance(data, (dict, list)):
            return data
    return value if value is not None else {}


def _clean_text(value) -> str:
    text = html.unescape(str(value or ""))
    text = HTML_TAG_RE.sub("", text)
    return " ".join(text.split())


def parse_duration(value) -> int:
    if isinstance(value, (int, float)):
        return max(0, int(value))
    text = str(value or "").strip()
    if not text:
        return 0
    if ":" in text:
        total = 0
        for part in text.split(":"):
            digits = re.sub(r"\D", "", part)
            if not digits:
                continue
            total = total * 60 + int(digits)
        return total
    match = re.search(r"\d+", text)
    return int(match.group(0)) if match else 0


def _published_at(raw) -> tuple[str, int]:
    try:
        timestamp = int(raw or 0)
    except (TypeError, ValueError):
        timestamp = 0
    if timestamp <= 0:
        return "", 0
    dt = datetime.fromtimestamp(timestamp, SHANGHAI).replace(tzinfo=None)
    return dt.isoformat(timespec="seconds"), timestamp


def _split_tags(value) -> list[str]:
    if isinstance(value, (list, tuple)):
        return [str(item).strip() for item in value if str(item).strip()]
    return [
        item.strip()
        for item in re.split(r"[,，、\s]+", str(value or ""))
        if item.strip()
    ]


def _video_item(
    *,
    bvid: str,
    aid,
    title: str,
    description: str,
    author_uid,
    author_name: str,
    tid,
    tags,
    duration,
    pub_ts,
    source: str,
    cid="",
    extra=None,
) -> dict:
    published, timestamp = _published_at(pub_ts)
    item_extra = dict(extra or {})
    item_extra["pub_ts"] = timestamp
    return {
        "item_type": "video",
        "content_id": str(bvid),
        "bvid": str(bvid),
        "aid": str(aid or ""),
        "cid": str(cid or ""),
        "dynamic_id": "",
        "title": _clean_text(title),
        "description": _clean_text(description),
        "author_uid": str(author_uid or ""),
        "author_name": _clean_text(author_name),
        "tid": int(tid or 0),
        "tags": [str(tag) for tag in (tags or [])],
        "duration": parse_duration(duration),
        "published_at": published,
        "source": source,
        "extra": item_extra,
    }


def parse_homepage(response) -> list[dict]:
    data = _unwrap(response)
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        items = data.get("item") or data.get("items") or data.get("list") or []
    else:
        items = []
    result = []
    for raw in items:
        if not isinstance(raw, dict):
            continue
        if raw.get("is_ad") or raw.get("ad_info") or raw.get("promotion"):
            continue
        bvid = str(raw.get("bvid") or "")
        if not bvid.startswith("BV"):
            continue
        owner = raw.get("owner") if isinstance(raw.get("owner"), dict) else {}
        tags = _split_tags(raw.get("tag") or raw.get("tname"))
        result.append(
            _video_item(
                bvid=bvid,
                aid=raw.get("aid") or raw.get("id"),
                title=raw.get("title") or "",
                description=raw.get("desc") or raw.get("description") or "",
                author_uid=owner.get("mid") or raw.get("mid"),
                author_name=owner.get("name") or raw.get("author") or "",
                tid=raw.get("tid") or raw.get("typeid") or 0,
                tags=tags,
                duration=raw.get("duration"),
                pub_ts=raw.get("pubdate") or raw.get("ctime"),
                source="homepage",
            )
        )
    return result


def parse_search(response) -> list[dict]:
    data = _unwrap(response)
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        items = data.get("result") or data.get("items") or data.get("list") or []
    else:
        items = []
    result = []
    for raw in items:
        if not isinstance(raw, dict):
            continue
        bvid = str(raw.get("bvid") or "")
        if not bvid.startswith("BV"):
            continue
        if str(raw.get("type") or "video").lower() not in ("video", ""):
            continue
        result.append(
            _video_item(
                bvid=bvid,
                aid=raw.get("aid"),
                title=raw.get("title") or "",
                description=raw.get("description") or raw.get("desc") or "",
                author_uid=raw.get("mid") or raw.get("author_mid"),
                author_name=raw.get("author") or raw.get("author_name") or "",
                tid=raw.get("typeid") or raw.get("tid") or 0,
                tags=_split_tags(raw.get("tag")),
                duration=raw.get("duration"),
                pub_ts=raw.get("pubdate") or raw.get("senddate"),
                source="search",
            )
        )
    return result


def _dynamic_base(raw: dict, source: str) -> tuple[dict, dict] | None:
    modules = raw.get("modules") if isinstance(raw.get("modules"), dict) else {}
    author = modules.get("module_author") if isinstance(
        modules.get("module_author"), dict
    ) else {}
    module_dynamic = modules.get("module_dynamic") if isinstance(
        modules.get("module_dynamic"), dict
    ) else {}
    major = module_dynamic.get("major") if isinstance(
        module_dynamic.get("major"), dict
    ) else {}
    desc_obj = module_dynamic.get("desc")
    desc = desc_obj.get("text") if isinstance(desc_obj, dict) else ""
    opus = major.get("opus") if isinstance(major.get("opus"), dict) else None
    opus_summary = opus.get("summary") if isinstance(opus, dict) else None
    opus_text = opus_summary.get("text") if isinstance(opus_summary, dict) else ""
    text = _clean_text(opus_text or desc or "")
    return {
        "modules": modules,
        "author": author,
        "module_dynamic": module_dynamic,
        "major": major,
        "text": text,
    }, raw


def parse_follow_feed(response) -> list[dict]:
    data = _unwrap(response)
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        items = data.get("items") or data.get("list") or []
    else:
        items = []
    result = []
    for raw in items:
        if not isinstance(raw, dict):
            continue
        extras = _dynamic_base(raw, "follow")
        if extras is None:
            continue
        parts, _ = extras
        author = parts["author"]
        major = parts["major"]
        text = parts["text"]
        dynamic_id = str(raw.get("id_str") or raw.get("id") or "")
        pub_ts = author.get("pub_ts") or raw.get("pub_ts") or 0
        archive = major.get("archive") if isinstance(major.get("archive"), dict) else None
        if archive:
            bvid = str(archive.get("bvid") or "")
            if not bvid.startswith("BV"):
                continue
            result.append(
                _video_item(
                    bvid=bvid,
                    aid=archive.get("aid"),
                    title=archive.get("title") or text,
                    description=archive.get("desc") or text,
                    author_uid=author.get("mid"),
                    author_name=author.get("name") or "",
                    tid=archive.get("tid") or 0,
                    tags=_split_tags(archive.get("tag")),
                    duration=archive.get("duration") or archive.get("duration_text"),
                    pub_ts=pub_ts,
                    source="follow",
                )
            )
            continue

        dynamic_type = str(parts["module_dynamic"].get("type") or "").upper()
        if any(
            marker in dynamic_type
            for marker in ("LIVE", "PGC", "BANGUMI", "ARTICLE", "CHEESE", "MEDIALIST")
        ):
            continue
        if not dynamic_id or not text:
            continue
        result.append({
            "item_type": "dynamic",
            "content_id": dynamic_id,
            "bvid": "",
            "aid": "",
            "cid": "",
            "dynamic_id": dynamic_id,
            "title": text[:80],
            "description": text,
            "author_uid": str(author.get("mid") or ""),
            "author_name": _clean_text(author.get("name") or ""),
            "tid": 0,
            "tags": [],
            "duration": 0,
            "published_at": _published_at(pub_ts)[0],
            "source": "follow",
            "extra": {"pub_ts": _published_at(pub_ts)[1]},
        })
    return result


def parse_hot_dynamics(items, source: str = "hot", limit: int = 5) -> list[dict]:
    result = []
    for raw in items or []:
        if not isinstance(raw, dict):
            continue
        extras = _dynamic_base(raw, source)
        if extras is None:
            continue
        parts, _ = extras
        major = parts["major"]
        if isinstance(major.get("archive"), dict):
            continue
        dynamic_type = str(parts["module_dynamic"].get("type") or "").upper()
        if any(
            marker in dynamic_type
            for marker in ("LIVE", "PGC", "BANGUMI", "ARTICLE", "CHEESE", "MEDIALIST")
        ):
            continue
        dynamic_id = str(raw.get("id_str") or raw.get("id") or "")
        text = parts["text"]
        if not dynamic_id or not text:
            continue
        author = parts["author"]
        pub_ts = author.get("pub_ts") or raw.get("pub_ts") or 0
        result.append({
            "item_type": "dynamic",
            "content_id": dynamic_id,
            "bvid": "",
            "aid": "",
            "cid": "",
            "dynamic_id": dynamic_id,
            "title": text[:80],
            "description": text,
            "author_uid": str(author.get("mid") or ""),
            "author_name": _clean_text(author.get("name") or ""),
            "tid": 0,
            "tags": [],
            "duration": 0,
            "published_at": _published_at(pub_ts)[0],
            "source": source,
            "extra": {"pub_ts": _published_at(pub_ts)[1]},
        })
        if len(result) >= limit:
            break
    return result


def parse_video_info(response, base: dict | None = None) -> dict:
    info = _unwrap(response)
    base = dict(base or {})
    owner = info.get("owner") if isinstance(info.get("owner"), dict) else {}
    pages = info.get("pages") if isinstance(info.get("pages"), list) else []
    cid = info.get("cid") or (pages[0].get("cid") if pages and isinstance(pages[0], dict) else "")
    bvid = info.get("bvid") or base.get("bvid") or ""
    return {
        "item_type": "video",
        "content_id": str(bvid or base.get("content_id") or ""),
        "bvid": str(bvid or ""),
        "aid": str(info.get("aid") or base.get("aid") or ""),
        "cid": str(cid or base.get("cid") or ""),
        "dynamic_id": "",
        "title": _clean_text(info.get("title") or base.get("title") or ""),
        "description": _clean_text(
            info.get("desc") or info.get("description") or base.get("description") or ""
        ),
        "author_uid": str(owner.get("mid") or info.get("mid") or base.get("author_uid") or ""),
        "author_name": _clean_text(
            owner.get("name") or info.get("author") or base.get("author_name") or ""
        ),
        "tid": int(info.get("tid") or base.get("tid") or 0),
        "tags": list(base.get("tags") or []),
        "duration": parse_duration(info.get("duration") or base.get("duration")),
        "published_at": base.get("published_at") or _published_at(info.get("pubdate"))[0],
        "source": base.get("source") or "detail",
        "extra": dict(base.get("extra") or {}),
        "video_rights": info.get("rights") if isinstance(info.get("rights"), dict) else {},
        "is_upower_exclusive": bool(info.get("is_upower_exclusive")),
    }


def parse_video_tags(response) -> list[str]:
    result = []
    for item in response or []:
        if isinstance(item, dict):
            name = item.get("tag_name") or item.get("name")
            if name:
                result.append(str(name))
        elif isinstance(item, str):
            result.append(item)
    return result


class ContentService:
    """聚合来源、维护内容池并抽样会话内容"""

    def __init__(
        self,
        repo,
        settings,
        client,
        request,
        profile: dict,
        rng,
        clock=None,
    ):
        self.repo = repo
        self.settings = settings
        self.client = client
        self.request = request
        self.profile = profile or {}
        self.rng = rng
        self.clock = clock

    def _excluded_uids(self) -> set[str]:
        return {str(uid) for uid in self.profile.get("excluded_uids", [])}

    def _exclude_keywords(self) -> list[str]:
        keywords = list(self.profile.get("exclude_keywords", []))
        for keyword in self.settings.exclude_keywords:
            if keyword not in keywords:
                keywords.append(keyword)
        return [keyword.lower() for keyword in keywords if keyword]

    def _repost_enabled(self) -> bool:
        return (
            "repost" in self.settings.actions
            and self.settings.daily_limits.get("repost", 0) > 0
            and self.settings.repost_daily > 0
            and not self.profile.get("cold_start", False)
        )

    def _is_excluded(self, item: dict, exclude_keywords=None, excluded_uids=None) -> bool:
        excluded_uids = (
            self._excluded_uids() if excluded_uids is None else excluded_uids
        )
        exclude_keywords = (
            self._exclude_keywords() if exclude_keywords is None else exclude_keywords
        )
        author = str(item.get("author_uid") or "")
        if author and author in excluded_uids:
            return True
        self_uid = str(self.profile.get("self_uid") or "")
        if author and self_uid and author == self_uid:
            return True
        text = " ".join([
            str(item.get("title") or ""),
            str(item.get("description") or ""),
            " ".join(str(tag) for tag in (item.get("tags") or [])),
        ]).lower()
        return any(keyword in text for keyword in exclude_keywords)

    def _video_detail_excluded(self, info: dict) -> bool:
        rights = info.get("video_rights") or {}
        if info.get("is_upower_exclusive"):
            return True
        for key in ("is_charge", "is_pay", "is_upower_exclusive", "is_upower_play"):
            if rights.get(key):
                return True
        return False

    def score_item(self, item: dict, now: datetime) -> tuple[float, float]:
        text = " ".join([
            item.get("title") or "",
            item.get("description") or "",
            " ".join(str(tag) for tag in (item.get("tags") or [])),
        ]).lower()
        raw_match = 0.0
        for keyword, weight in (self.profile.get("keywords") or {}).items():
            if str(keyword).lower() in text:
                raw_match += float(weight)
        tid_key = str(item.get("tid") or 0)
        raw_match += float((self.profile.get("tids") or {}).get(tid_key, 0))
        author_key = str(item.get("author_uid") or "")
        author_weight = float(
            (self.profile.get("preferred_ups") or {}).get(author_key, 0)
        )
        raw_match += author_weight
        if author_key and author_key in {
            str(uid) for uid in self.profile.get("following_uids", [])
        }:
            raw_match += 0.15
        match_score = 1.0 - math.exp(-max(0.0, raw_match) / 2.5)

        source_prior = SOURCE_PRIOR.get(item.get("source") or "", 0.2)
        pub_ts = int((item.get("extra") or {}).get("pub_ts") or 0)
        freshness = 0.0
        if pub_ts > 0:
            age_seconds = max(0.0, now.timestamp() - pub_ts)
            age_days = age_seconds / 86400.0
            freshness = max(0.0, 1.0 - age_days / 30.0) * 0.5
        author_pref = min(0.6, author_weight * 0.3)
        perturbation = self.rng.uniform(0.0, 0.6)
        score = match_score * 2.0 + source_prior + freshness + author_pref + perturbation
        return round(score, 4), round(match_score, 4)

    def _prefilter(self, item: dict, excluded_uids, exclude_keywords) -> bool:
        if item.get("item_type") == "video":
            if not str(item.get("bvid") or "").startswith("BV"):
                return False
        elif item.get("item_type") == "dynamic":
            if not item.get("dynamic_id"):
                return False
        else:
            return False
        if item.get("extra", {}).get("is_ad"):
            return False
        return not self._is_excluded(item, exclude_keywords, excluded_uids)

    async def _fetch_source(self, label: str, operation, errors: list):
        try:
            return await self.request(label, operation)
        except (CircuitBroken, ApiLimitExceeded):
            raise
        except Exception as exc:
            errors.append(f"{label}: {sanitize_error(exc)}")
            return None

    async def _detail_video(
        self,
        item: dict,
        errors: list,
        detail_budget: list[int],
        tag_budget: list[int],
    ) -> dict | None:
        if detail_budget[0] <= 0:
            return item
        detail_budget[0] -= 1
        try:
            response = await self.request(
                "获取视频详情失败",
                lambda: self.client.get_video_info(item["bvid"]),
            )
        except (CircuitBroken, ApiLimitExceeded):
            raise
        except Exception as exc:
            errors.append(f"视频详情: {sanitize_error(exc)}")
            return item
        merged = parse_video_info(response, item)
        if self._video_detail_excluded(merged):
            return None
        merged.pop("video_rights", None)
        merged.pop("is_upower_exclusive", None)
        if not merged.get("tags") and tag_budget[0] > 0:
            tag_budget[0] -= 1
            try:
                tags_response = await self.request(
                    "获取视频标签失败",
                    lambda: self.client.get_video_tags(merged["bvid"]),
                )
                merged["tags"] = parse_video_tags(tags_response)
            except (CircuitBroken, ApiLimitExceeded):
                raise
            except Exception as exc:
                errors.append(f"视频标签: {sanitize_error(exc)}")
        return merged

    async def refresh(
        self,
        now: datetime,
        required_count: int = 0,
        force: bool = False,
    ) -> dict:
        self.repo.prune_content(now)
        available = self.repo.count_available()
        available_dynamic = self.repo.count_available("dynamic")
        required_dynamic = (
            self.settings.repost_daily if self._repost_enabled() else 0
        )
        if (
            not force
            and available >= REFRESH_LOW_WATER
            and available >= required_count
            and available_dynamic >= required_dynamic
        ):
            return {"refreshed": False, "added": 0, "available": available, "errors": []}

        errors: list[str] = []
        excluded_uids = self._excluded_uids()
        exclude_keywords = self._exclude_keywords()
        self_uid = str(self.profile.get("self_uid") or "")
        if self_uid:
            excluded_uids.add(self_uid)

        raw_candidates: list[dict] = []

        homepage_data = await self._fetch_source(
            "获取首页推荐失败",
            lambda: self.client.get_homepage_videos(),
            errors,
        )
        if homepage_data is not None:
            raw_candidates.extend(parse_homepage(homepage_data))

        follow_data = await self._fetch_source(
            "获取关注动态失败",
            lambda: self.client.get_follow_feed_page(),
            errors,
        )
        if follow_data is not None:
            raw_candidates.extend(parse_follow_feed(follow_data))

        repost_possible = self._repost_enabled()
        has_dynamic_candidate = any(
            item.get("item_type") == "dynamic" for item in raw_candidates
        )
        if (
            available_dynamic < required_dynamic
            and not has_dynamic_candidate
            and repost_possible
        ):
            hot_items = await self._fetch_source(
                "获取热门动态失败",
                lambda: self.client.get_hot_dynamics(),
                errors,
            )
            if hot_items:
                raw_candidates.extend(parse_hot_dynamics(hot_items, limit=5))

        # 来源不足时按配置关键词搜索，每天最多 2 次
        filtered = [
            item
            for item in raw_candidates
            if self._prefilter(item, excluded_uids, exclude_keywords)
        ]
        projected = self.repo.count_available() + len(filtered)
        if projected < max(required_count, REFRESH_LOW_WATER):
            search_calls = 0
            for keyword in self.settings.interest_keywords:
                if search_calls >= MAX_SEARCHES_PER_DAY:
                    break
                if not self.repo.consume_search_call(
                    now.strftime("%Y-%m-%d"), MAX_SEARCHES_PER_DAY
                ):
                    break
                search_calls += 1
                search_data = await self._fetch_source(
                    "搜索视频失败",
                    lambda keyword=keyword: self.client.search_videos(keyword),
                    errors,
                )
                if search_data is None:
                    continue
                filtered.extend(
                    item
                    for item in parse_search(search_data)
                    if self._prefilter(item, excluded_uids, exclude_keywords)
                )
                if (
                    self.repo.count_available() + len(filtered)
                    >= max(required_count, REFRESH_LOW_WATER)
                ):
                    break

        # 去重并跳过已知/30 天内已消费内容
        recent_consumed = self.repo.recently_consumed_keys(now)
        unique: dict[tuple[str, str], dict] = {}
        for item in filtered:
            key = (item["item_type"], item["content_id"])
            if key in unique or key in recent_consumed:
                continue
            existing = self.repo.get_content(*key)
            if existing is not None:
                continue
            unique[key] = item

        candidates = list(unique.values())
        # 优先补齐有画像匹配的候选
        candidates.sort(
            key=lambda item: self.score_item(item, now)[0],
            reverse=True,
        )

        detail_budget = [DETAIL_FETCH_LIMIT]
        tag_budget = [3]
        added = 0
        dynamic_available = self.repo.count_available("dynamic")
        for item in candidates:
            prepared = item
            if item["item_type"] == "video":
                prepared = await self._detail_video(
                    item, errors, detail_budget, tag_budget
                )
                if prepared is None:
                    continue
                if self._is_excluded(prepared, exclude_keywords, excluded_uids):
                    continue
            elif dynamic_available >= MAX_DYNAMIC_POOL:
                continue

            score, match_score = self.score_item(prepared, now)
            prepared["score"] = score
            prepared["match_score"] = match_score
            prepared["status"] = "available"
            self.repo.upsert_content(prepared, now)
            added += 1
            if prepared["item_type"] == "dynamic":
                dynamic_available += 1
            if detail_budget[0] <= 0 and added >= DETAIL_FETCH_LIMIT:
                pass

            if self.repo.count_available() >= CONTENT_POOL_LIMIT:
                self.repo.prune_content(now)
                break

        self.repo.prune_content(now)
        return {
            "refreshed": True,
            "added": added,
            "available": self.repo.count_available(),
            "errors": errors,
        }

    def select_items(self, count: int) -> list[dict]:
        if count <= 0:
            return []
        available = self.repo.get_available_content()
        if not available:
            return []
        remaining = available[: max(count * 4, 30)]
        if self._repost_enabled():
            keys = {
                (item.get("item_type"), item.get("content_id"))
                for item in remaining
            }
            dynamics = [
                item
                for item in available
                if item.get("item_type") == "dynamic"
            ]
            for item in dynamics[: self.settings.repost_daily]:
                key = (item.get("item_type"), item.get("content_id"))
                if key not in keys:
                    remaining.append(item)
                    keys.add(key)
        selected: list[dict] = []
        last_author = None
        recent_tids: list[int] = []
        dynamic_limit = max(1, count // 4)
        dynamic_count = 0
        min_dynamic = (
            1
            if self._repost_enabled()
            and any(
                item.get("item_type") == "dynamic" for item in remaining
            )
            else 0
        )
        while remaining and len(selected) < count:
            allowed = []
            for item in remaining:
                author = str(item.get("author_uid") or "")
                tid = int(item.get("tid") or 0)
                if author and last_author and author == last_author:
                    continue
                if len(recent_tids) >= 2 and tid == recent_tids[-1] == recent_tids[-2]:
                    continue
                if (
                    item.get("item_type") == "dynamic"
                    and dynamic_count >= dynamic_limit
                ):
                    continue
                allowed.append(item)
            if dynamic_count < min_dynamic:
                forced = [
                    item
                    for item in allowed
                    if item.get("item_type") == "dynamic"
                ]
                if forced:
                    allowed = forced
            if not allowed:
                # 候选不足时放宽作者与分区约束，但仍避免连续同一作者
                allowed = [
                    item
                    for item in remaining
                    if not (
                        last_author
                        and str(item.get("author_uid") or "") == last_author
                    )
                ] or list(remaining)
                if (
                    dynamic_count >= max(1, count // 3)
                    and all(item.get("item_type") == "dynamic" for item in allowed)
                ):
                    allowed = [
                        item for item in remaining if item.get("item_type") != "dynamic"
                    ] or allowed
            weights = [max(0.05, float(item.get("score") or 0)) for item in allowed]
            chosen = self.rng.choices(allowed, weights=weights, k=1)[0]
            remaining.remove(chosen)
            selected.append(chosen)
            author = str(chosen.get("author_uid") or "")
            if author:
                last_author = author
            recent_tids.append(int(chosen.get("tid") or 0))
            if chosen.get("item_type") == "dynamic":
                dynamic_count += 1
        return selected
