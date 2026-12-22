"""自动发现潜在抽奖聚合账号，写入候选池等待确认"""

import asyncio
import random
from dataclasses import dataclass

from .bili_client import BiliClient
from .classifier import classify_dynamics
from .parser import extract_dynamic_id, extract_opus_links
from .redact import sanitize_error
from .sources import extract_author_from_feed_item
from .state import StateStore

DEFAULT_DISCOVERY_KEYWORDS = ("抽奖汇总", "互动抽奖", "转发抽奖")


@dataclass
class DiscoverySummary:
    scanned_follow: int = 0
    scanned_search: int = 0
    follow_hits: int = 0
    search_hits: int = 0
    new_records: int = 0

    def add(self, other: "DiscoverySummary"):
        self.scanned_follow += other.scanned_follow
        self.scanned_search += other.scanned_search
        self.follow_hits += other.follow_hits
        self.search_hits += other.search_hits
        self.new_records += other.new_records


def _to_int(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _coerce_uids(uids) -> set:
    result = set()
    for uid in uids or set():
        value = _to_int(uid)
        if value:
            result.add(value)
    return result


def inspect_roundup_item(
    item: dict,
    min_links: int = 2,
) -> tuple[bool, bool, str]:
    """判断动态是否为聚合抽奖帖，返回 (是否命中, 是否平铺, 示例链接)"""
    links = extract_opus_links(item)
    link_ids = {
        extract_dynamic_id(link.get("url", ""))
        for link in links
    }
    link_ids.discard("")
    if len(link_ids) < min_links:
        return False, False, ""

    classified = classify_dynamics([item])
    has_category = any(classified.values())
    sample_url = links[0]["url"] if links else ""
    return True, not has_category, sample_url


async def discover_from_follow_feed(
    client: BiliClient,
    store: StateStore,
    limit: int = 200,
    exclude_uids=None,
    min_links: int = 2,
) -> DiscoverySummary:
    summary = DiscoverySummary()
    excluded = _coerce_uids(exclude_uids)
    offset = None

    while summary.scanned_follow < limit:
        result = await client.get_follow_feed_page(offset=offset)
        if not isinstance(result, dict):
            break

        items = result.get("items") or []
        if not items:
            break

        for item in items:
            if summary.scanned_follow >= limit:
                break
            summary.scanned_follow += 1
            if not isinstance(item, dict):
                continue

            dyn_id = str(item.get("id_str") or "")
            author_name, author_uid = extract_author_from_feed_item(item)
            author_uid = _to_int(author_uid)
            if not dyn_id or not author_uid or author_uid in excluded:
                continue

            matched, flat, sample_url = inspect_roundup_item(
                item, min_links=min_links
            )
            if not matched:
                continue

            summary.follow_hits += 1
            if store.record_discovered_source(
                author_uid,
                name=str(author_name or ""),
                source="follow",
                event_id=dyn_id,
                sample_url=sample_url,
                flat=flat,
            ):
                summary.new_records += 1

        if summary.scanned_follow >= limit:
            break
        if not result.get("has_more"):
            break
        new_offset = result.get("offset")
        if new_offset is None or new_offset == offset:
            break
        offset = new_offset
        await asyncio.sleep(random.uniform(1.0, 2.0))

    return summary


async def discover_from_user_search(
    client: BiliClient,
    store: StateStore,
    keywords=None,
    pages: int = 1,
    page_size: int = 20,
    exclude_uids=None,
) -> DiscoverySummary:
    summary = DiscoverySummary()
    excluded = _coerce_uids(exclude_uids)
    keyword_list = list(keywords or [])

    for keyword in keyword_list:
        for page in range(1, max(1, pages) + 1):
            try:
                result = await client.search_users(
                    keyword,
                    page=page,
                    page_size=page_size,
                )
            except Exception as e:
                print(f"搜索用户失败（{keyword}）: {sanitize_error(e)}")
                break

            users = result.get("result") if isinstance(result, dict) else None
            if not isinstance(users, list) or not users:
                break

            for user in users:
                if not isinstance(user, dict):
                    continue
                uid = _to_int(user.get("mid"))
                if not uid or uid in excluded:
                    continue
                summary.scanned_search += 1
                summary.search_hits += 1
                if store.record_discovered_source(
                    uid,
                    name=str(user.get("uname") or ""),
                    source=f"search:{keyword}",
                    event_id=f"search:{keyword}",
                    sample_url=f"https://space.bilibili.com/{uid}",
                ):
                    summary.new_records += 1

            if len(users) < page_size:
                break
            await asyncio.sleep(random.uniform(1.0, 2.0))

        if keyword_list and keyword != keyword_list[-1]:
            await asyncio.sleep(random.uniform(1.0, 2.0))

    return summary


async def discover_sources(
    client: BiliClient,
    store: StateStore,
    *,
    follow_limit: int = 200,
    keywords=None,
    search_pages: int = 1,
    search_page_size: int = 20,
    exclude_uids=None,
    min_links: int = 2,
) -> DiscoverySummary:
    summary = DiscoverySummary()
    try:
        follow_summary = await discover_from_follow_feed(
            client,
            store,
            limit=follow_limit,
            exclude_uids=exclude_uids,
            min_links=min_links,
        )
        summary.add(follow_summary)
    except Exception as e:
        print(f"扫描关注流失败: {sanitize_error(e)}")

    if keywords:
        search_summary = await discover_from_user_search(
            client,
            store,
            keywords=keywords,
            pages=search_pages,
            page_size=search_page_size,
            exclude_uids=exclude_uids,
        )
        summary.add(search_summary)
    return summary
