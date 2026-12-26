"""动态来源：从 UP 主、关注流和旧动态中获取抽奖候选数据"""

import asyncio
import random
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Protocol

from .bili_client import BiliClient
from .classifier import classify_dynamics, get_opus_id
from .normalize import (
    extract_author_uid,
    extract_links,
    extract_text,
    get_modules,
    get_publish_timestamp as _get_publish_timestamp,
)
from .parser import extract_dynamic_id, extract_opus_links
from .redact import sanitize_error
from .utils import load_crawled_ids, save_crawled_ids

LOTTERY_DETECT_KEYWORDS = [
    "抽奖", "抽送", "抽一位", "抽两位", "抽二位",
    "抽1位", "抽2位", "抽3位", "抽4位", "抽5位",
    "抽6位", "抽7位", "抽8位", "抽9位", "抽10位",
    "抽一名", "抽两名", "互动有奖",
]

# 常见口语化抽奖表述，如“抽三个人”“随机抽出1名”“揪2位粉丝”
LOTTERY_DETECT_PATTERNS = (
    re.compile(
        r"抽(?:出|取)?\s*(?:\d+|[零一二两三四五六七八九十]+)?\s*"
        r"(?:位|人|名|个|份|台|件|宝子|粉丝)"
    ),
    re.compile(
        r"揪\s*(?:\d+|[零一二两三四五六七八九十]+)?\s*"
        r"(?:位|人|名|个|份|宝子|粉丝)"
    ),
    re.compile(r"揪\s*\d+"),
)

# 中奖公告/开奖结果不是可参与抽奖，避免在关注流中误参与
WINNING_ANNOUNCEMENT_PATTERNS = (
    re.compile(r"恭喜.{0,80}?(中奖|获奖|抽中|抽得|获得)"),
    re.compile(r"(中奖|开奖)(名单|公告|结果|公示|通知)"),
    re.compile(r"(中奖|获奖)名单"),
    re.compile(r"已(开奖|公布中奖|公布开奖|私信通知|后台私信)"),
    re.compile(r"抽奖结果(已|如下|公布|出炉|公示|揭晓)"),
)


def get_publish_timestamp(opus_info: dict) -> int:
    """从 opus_info 中提取动态的发布时间戳"""
    return _get_publish_timestamp(opus_info)


def extract_text_from_feed_item(item: dict) -> str:
    """从动态卡片中提取文字内容，兼容新旧结构"""
    return extract_text(item)


def extract_author_from_feed_item(item: dict) -> tuple:
    """从 item dict 提取作者信息，返回 (name, mid)"""
    modules = get_modules(item)
    if isinstance(modules, dict):
        author = modules.get("module_author")
        if isinstance(author, dict):
            return (author.get("name", ""), extract_author_uid(item))
    elif isinstance(modules, list):
        for mod in modules:
            if not isinstance(mod, dict):
                continue
            author = mod.get("module_author")
            if isinstance(author, dict):
                return (author.get("name", ""), extract_author_uid(item))
    return ("", 0)


def is_winning_announcement(text: str) -> bool:
    """判断文字是否为中奖公告/开奖结果，而非可参与的抽奖"""
    if not text:
        return False
    return any(pattern.search(text) for pattern in WINNING_ANNOUNCEMENT_PATTERNS)


def is_lottery_text(text: str) -> bool:
    """判断文字是否包含抽奖相关关键词，排除中奖公告"""
    if not text or is_winning_announcement(text):
        return False
    for kw in LOTTERY_DETECT_KEYWORDS:
        if kw in text:
            return True
    return any(pattern.search(text) for pattern in LOTTERY_DETECT_PATTERNS)


def extract_dynamic_content(info: dict) -> str:
    """从单条动态详情中提取文字内容"""
    return extract_text(info)


def extract_author_uid_from_dynamic_info(info: dict) -> int:
    """从单条动态详情中提取作者 UID"""
    return extract_author_uid(info)


async def fetch_up_dynamics(
    uid: int,
    client: BiliClient,
    limit: int = 20,
    max_age_hours: int = 168,
    skip_ids: set | None = None,
    store=None,
) -> list:
    """爬取指定 UP 主的最新动态，自动过滤过时和已处理动态

    Args:
        uid: UP 主 UID
        client: B站 API 客户端
        limit: 每次最多处理多少条
        max_age_hours: 动态最大时效（小时），超过此时间的跳过
        skip_ids: 要跳过的动态 ID 集合（如已参与记录），
                  传入后取代 crawled_ids 作为去重依据
        store: 可选 StateStore，传入后已爬取 ID 读写状态库而非 JSON
    """
    crawled_ids = store.crawled_ids() if store is not None else load_crawled_ids()
    now = time.time()

    dynamics = await client.get_user_dynamic_list(uid)

    new_ids = []
    seen_ids = set()
    new_dynamics = []
    for d in dynamics[:limit]:
        try:
            dyn_id = str(d.get_dynamic_id())
            if not dyn_id:
                continue

            if skip_ids is not None:
                if dyn_id in skip_ids:
                    continue
            else:
                if dyn_id in crawled_ids:
                    continue

            if dyn_id in seen_ids:
                continue

            opus_info = await client.get_opus_info(d)

            if not isinstance(opus_info, dict):
                print(f"动态 {dyn_id} 返回非预期数据格式，跳过")
                continue

            pub_ts = get_publish_timestamp(opus_info)
            if pub_ts and (now - pub_ts) > max_age_hours * 3600:
                print(f"动态 {dyn_id} 已超过 {max_age_hours} 小时，跳过")
                continue

            new_dynamics.append(opus_info)
            new_ids.append(dyn_id)
            seen_ids.add(dyn_id)
            await asyncio.sleep(random.uniform(1.0, 2.0))
        except Exception as e:
            print(f"获取动态详情失败: {sanitize_error(e)}")
            continue

    if new_ids:
        if store is not None:
            store.add_crawled_ids(new_ids)
        else:
            crawled_ids.extend(new_ids)
            save_crawled_ids(crawled_ids)

    return new_dynamics


async def get_dynamic_content(dynamic_id: str, client: BiliClient) -> str:
    """获取动态的文字内容（用于解析转发抽奖要求）"""
    info = await client.get_dynamic_info(dynamic_id)
    if not isinstance(info, dict):
        raise ValueError(f"Unexpected info type: {type(info)}")
    return extract_dynamic_content(info)


async def get_dynamic_author_uid(dynamic_id: str, client: BiliClient) -> int:
    """获取动态的作者 UID"""
    info = await client.get_dynamic_info(dynamic_id)
    if not isinstance(info, dict):
        raise ValueError(f"Unexpected info type: {type(info)}")
    return extract_author_uid_from_dynamic_info(info)


async def get_dynamic_detail(
    dynamic_id: str,
    client: BiliClient,
) -> tuple[str, int]:
    """一次详情请求同时获取动态正文和作者 UID"""
    info = await client.get_dynamic_info(dynamic_id)
    if not isinstance(info, dict):
        raise ValueError(f"Unexpected info type: {type(info)}")
    return (
        extract_dynamic_content(info),
        extract_author_uid_from_dynamic_info(info),
    )


async def get_dynamic_detail_with_timestamp(
    dynamic_id: str,
    client: BiliClient,
) -> tuple[str, int, int]:
    """一次详情请求同时获取动态正文、作者 UID 和发布时间戳"""
    info = await client.get_dynamic_info(dynamic_id)
    if not isinstance(info, dict):
        raise ValueError(f"Unexpected info type: {type(info)}")
    return (
        extract_dynamic_content(info),
        extract_author_uid_from_dynamic_info(info),
        get_publish_timestamp(info),
    )


async def fetch_follow_lotteries(
    client: BiliClient,
    limit: int = 200,
    skip_ids: set | None = None,
    exclude_uids: set | None = None,
) -> list:
    """获取关注动态流，筛选出抽奖动态

    Args:
        client: B站 API 客户端
        limit: 最多检查多少条动态
        skip_ids: 要跳过的动态 ID 集合（如已参与记录）
        exclude_uids: 要排除的作者 UID 集合（如自己、抽奖汇总号）

    Returns:
        list[dict]: {dyn_id, author_uid, content, author_name}
    """
    if skip_ids is None:
        skip_ids = set()
    if exclude_uids is None:
        exclude_uids = set()

    candidates = []
    seen_candidate_ids = set()
    offset = None
    page = 0
    total_checked = 0

    while total_checked < limit:
        result = await client.get_follow_feed_page(offset=offset)
        page += 1
        items = result.get("items", [])
        if not items:
            break

        for item in items:
            if total_checked >= limit:
                break
            total_checked += 1

            dyn_id = str(item.get("id_str", ""))
            if not dyn_id:
                continue

            top_author_name, top_author_uid = extract_author_from_feed_item(item)
            author_name, author_uid = top_author_name, top_author_uid
            text = extract_text_from_feed_item(item)

            # 转发动态的抽奖正文和目标是 orig 动态，不能只看转发者顶层文本
            if _is_forward_dynamic(item):
                origin_id = _get_forward_origin_id(item)
                if not origin_id:
                    continue
                dyn_id = origin_id
                orig = item.get("orig")
                if isinstance(orig, dict):
                    orig_name, orig_uid = extract_author_from_feed_item(orig)
                    orig_text = extract_text_from_feed_item(orig)
                    if orig_text:
                        text = f"{text}\n{orig_text}" if text else orig_text
                    if orig_name:
                        author_name = orig_name
                    if orig_uid:
                        author_uid = orig_uid

            if dyn_id in skip_ids or dyn_id in seen_candidate_ids:
                continue
            if top_author_uid and top_author_uid in exclude_uids:
                continue
            if author_uid and author_uid in exclude_uids:
                continue
            if not author_uid:
                continue
            if not is_lottery_text(text):
                continue

            seen_candidate_ids.add(dyn_id)
            candidates.append({
                "dyn_id": dyn_id,
                "author_uid": author_uid,
                "content": text,
                "author_name": author_name,
            })

        if total_checked >= limit:
            break

        if not result.get("has_more"):
            break
        new_offset = result.get("offset")
        if new_offset is None or new_offset == offset:
            break
        offset = new_offset
        await asyncio.sleep(random.uniform(1.0, 2.0))

    print(f"  已扫描 {total_checked} 条（{page} 页）")
    if candidates:
        print(f"  筛选出 {len(candidates)} 条抽奖动态")
    return candidates


def _to_int(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _feed_item_id(item: dict) -> str:
    if not isinstance(item, dict):
        return ""
    dyn_id = item.get("id_str") or item.get("id")
    if dyn_id:
        return str(dyn_id)
    return get_opus_id(item)


async def _fetch_target_feed_pages(
    client: BiliClient,
    uid: int,
    limit: int,
    max_age_hours: int,
    cursor: str | None,
    skip_ids: set | None = None,
) -> tuple[list, str | None]:
    now = time.time()
    cutoff = now - max_age_hours * 3600
    raw_dynamics = []
    seen_ids = set()
    offset = None
    total_checked = 0
    max_seen_id = cursor or ""
    max_seen_num = _to_int(cursor)

    # 有了游标后必须翻到旧游标处，否则会把新游标之前未抓的新动态跳过；
    # 首次无游标时仍用 limit 控制回填量。
    max_items = limit if cursor is None else None

    while max_items is None or total_checked < max_items:
        result = await client.get_user_feed_page(uid, offset=offset)
        if not isinstance(result, dict):
            break

        items = result.get("items") or []
        if not items:
            break

        reached_cursor = False
        page_has_fresh = False
        for item in items:
            if max_items is not None and total_checked >= max_items:
                break
            total_checked += 1

            dyn_id = _feed_item_id(item)
            if not dyn_id:
                continue

            dyn_num = _to_int(dyn_id)
            if dyn_num > max_seen_num:
                max_seen_num = dyn_num
                max_seen_id = dyn_id

            if cursor and dyn_id == cursor:
                reached_cursor = True
                break

            pub_ts = get_publish_timestamp(item)
            if not pub_ts or pub_ts >= cutoff:
                page_has_fresh = True

            if skip_ids and dyn_id in skip_ids:
                continue

            if dyn_id in seen_ids:
                continue
            seen_ids.add(dyn_id)

            if pub_ts and pub_ts < cutoff:
                continue

            raw_dynamics.append(item)

        if reached_cursor:
            break
        if max_items is not None and total_checked >= max_items:
            break
        if not result.get("has_more"):
            break
        if items and not page_has_fresh:
            break
        new_offset = result.get("offset")
        if new_offset is None or new_offset == offset:
            break
        offset = new_offset
        await asyncio.sleep(random.uniform(1.0, 2.0))

    next_cursor = max_seen_id or cursor
    return raw_dynamics, next_cursor


_DYNAMIC_URL_RE = re.compile(r"(t\.bilibili\.com/|bilibili\.com/opus/)")
_ARTICLE_TYPES = {"DYNAMIC_TYPE_ARTICLE"}
_AGGREGATOR_LINK_MARKERS = (
    "抽奖合集",
    "开奖部分",
    "充电专栏",
    "临期/速看",
    "今日全部",
    "史上最全抽奖",
)


def _extract_lottery_dyn_id(url: str) -> str:
    if not isinstance(url, str) or not _DYNAMIC_URL_RE.search(url):
        return ""
    return extract_dynamic_id(url)


def _is_article_dynamic(info: dict) -> bool:
    if not isinstance(info, dict):
        return False
    if str(info.get("type") or "") in _ARTICLE_TYPES:
        return True
    item = info.get("item")
    if isinstance(item, dict):
        return str(item.get("type") or "") in _ARTICLE_TYPES
    return False


def _merge_content_links(*groups) -> list:
    """合并多组链接并过滤聚合号内部跳转链接"""
    merged = []
    seen_urls = set()
    for group in groups:
        for item in group or []:
            if not isinstance(item, dict):
                continue
            url = str(item.get("url") or "").strip()
            if not url:
                continue
            if url.startswith("//"):
                url = "https:" + url
            url = url.split("?")[0]
            name = str(item.get("name") or "").replace("\u200b", "").strip()
            if any(marker in name for marker in _AGGREGATOR_LINK_MARKERS):
                continue
            if url in seen_urls:
                continue
            seen_urls.add(url)
            merged.append({"name": name, "url": url})
    return merged


@dataclass(frozen=True)
class LotteryCandidate:
    """所有抽奖来源统一输出的候选动态"""

    dyn_id: str
    kind: str
    author_uid: int = 0
    author_name: str = ""
    content: str = ""
    url: str = ""
    name: str = ""
    origin_dyn_id: str = ""


@dataclass
class SourceFetchResult:
    """来源抓取结果，raw_dynamics 用于兼容保存和旧命令"""

    candidates: list[LotteryCandidate] = field(default_factory=list)
    raw_dynamics: list[dict] = field(default_factory=list)
    next_cursor: str | None = None
    failed_source_ids: list[str] = field(default_factory=list)


class LotterySource(Protocol):
    """抽奖来源适配器接口"""

    name: str

    async def fetch(
        self,
        client: BiliClient,
        *,
        limit: int = 20,
        process_limit: int | None = None,
        skip_ids: set | None = None,
        exclude_uids: set | None = None,
        cursor: str | None = None,
        store=None,
    ) -> SourceFetchResult:
        ...


class TargetAccountSource:
    """目标 UP 主/汇总号来源，兼容分类汇总与平铺链接两种模式"""

    name = "target_account"

    def __init__(
        self,
        uid: int,
        flat: bool = False,
        max_age_hours: int = 168,
    ):
        self.uid = uid
        self.flat = flat
        self.max_age_hours = max_age_hours

    async def fetch(
        self,
        client: BiliClient,
        *,
        limit: int = 20,
        process_limit: int | None = None,
        skip_ids: set | None = None,
        exclude_uids: set | None = None,
        cursor: str | None = None,
        store=None,
    ) -> SourceFetchResult:
        raw_dynamics, next_cursor = await _fetch_target_feed_pages(
            client,
            self.uid,
            limit=limit,
            max_age_hours=self.max_age_hours,
            cursor=cursor,
            skip_ids=skip_ids,
        )
        if store is not None:
            store.record_source_dynamics(
                self.uid,
                [_feed_item_id(item) for item in raw_dynamics],
            )
            processed_ids = store.processed_source_dynamic_ids(self.uid)
            selected = [
                item for item in raw_dynamics
                if _feed_item_id(item) not in processed_ids
            ]
        else:
            selected = raw_dynamics

        candidates = []
        seen = set()
        recognized_dyn_ids = set()
        all_link_ids = set()
        failed_source_ids = []

        for opus_info in selected:
            origin_id = _feed_item_id(opus_info)
            for link in extract_links(opus_info):
                link_id = _extract_lottery_dyn_id(link["url"])
                if link_id:
                    all_link_ids.add(link_id)

            entries: list[tuple[str, dict]] = []
            if _is_forward_dynamic(opus_info):
                forward_origin_id = _get_forward_origin_id(opus_info)
                if forward_origin_id:
                    orig = opus_info.get("orig")
                    orig = orig if isinstance(orig, dict) else {}
                    entries.append(("forward", {
                        "url": f"https://t.bilibili.com/{forward_origin_id}",
                        "name": extract_text(orig)[:40],
                        "author_uid": extract_author_uid(orig) if orig else 0,
                    }))
            if self.flat:
                links = extract_opus_links(opus_info)
                if _is_article_dynamic(opus_info) and origin_id:
                    try:
                        page_links = await client.get_opus_page_links(origin_id)
                        if not page_links and not links:
                            raise RuntimeError(
                                "图文正文未解析到任何链接，页面结构可能已变化"
                            )
                        links = _merge_content_links(page_links, links)
                        await asyncio.sleep(random.uniform(1.0, 2.0))
                    except Exception as e:
                        print(
                            f"获取图文正文链接失败 UID {self.uid} "
                            f"动态 {origin_id}: {sanitize_error(e)}"
                        )
                        failed_source_ids.append(origin_id)
                else:
                    links = _merge_content_links(links)
                for item in links:
                    entries.append(("forward", item))
            else:
                classified = classify_dynamics([opus_info])
                for kind in ("forward", "charge", "subscribe", "interact"):
                    for item in classified[kind]:
                        entries.append((kind, item))
                if (
                    not entries
                    and _is_article_dynamic(opus_info)
                    and origin_id
                ):
                    try:
                        page_links = await client.get_opus_page_links(origin_id)
                        if not page_links:
                            raise RuntimeError(
                                "图文正文未解析到任何链接，页面结构可能已变化"
                            )
                        for item in _merge_content_links(page_links):
                            entries.append(("forward", item))
                        await asyncio.sleep(random.uniform(1.0, 2.0))
                    except Exception as e:
                        print(
                            f"获取图文正文链接失败 UID {self.uid} "
                            f"动态 {origin_id}: {sanitize_error(e)}"
                        )
                        failed_source_ids.append(origin_id)

            for kind, item in entries:
                url = item.get("url", "")
                dyn_id = _extract_lottery_dyn_id(url)
                if not dyn_id:
                    continue

                recognized_dyn_ids.add(dyn_id)
                if skip_ids and dyn_id in skip_ids:
                    continue

                key = (kind, dyn_id)
                if key in seen:
                    continue
                seen.add(key)

                candidates.append(LotteryCandidate(
                    dyn_id=dyn_id,
                    kind=kind,
                    author_uid=item.get("author_uid", 0) or 0,
                    name=item.get("name", "") or "",
                    url=url,
                    origin_dyn_id=origin_id,
                ))

        unclassified = all_link_ids - recognized_dyn_ids
        if unclassified:
            sample = ", ".join(sorted(unclassified)[:3])
            print(
                f"警告: UID {self.uid} 有 {len(unclassified)} 个动态链接"
                f"未匹配到抽奖分类，账号格式或分类标题可能已变化: {sample}"
            )

        return SourceFetchResult(
            candidates=candidates,
            raw_dynamics=raw_dynamics,
            next_cursor=next_cursor,
            failed_source_ids=failed_source_ids,
        )


class FollowFeedSource:
    """关注动态流来源"""

    name = "follow_feed"

    async def fetch(
        self,
        client: BiliClient,
        *,
        limit: int = 200,
        process_limit: int | None = None,
        skip_ids: set | None = None,
        exclude_uids: set | None = None,
        cursor: str | None = None,
    ) -> SourceFetchResult:
        raw_candidates = await fetch_follow_lotteries(
            client,
            limit=limit,
            skip_ids=skip_ids,
            exclude_uids=exclude_uids,
        )
        candidates = [
            LotteryCandidate(
                dyn_id=c["dyn_id"],
                kind="forward",
                author_uid=c["author_uid"],
                author_name=c["author_name"],
                content=c["content"],
                url=f"https://t.bilibili.com/{c['dyn_id']}",
                origin_dyn_id=c["dyn_id"],
            )
            for c in raw_candidates
        ]
        if process_limit is not None:
            candidates = candidates[:process_limit]
        return SourceFetchResult(candidates=candidates)


def _is_forward_dynamic(item: dict) -> bool:
    """判断动态是否为转发，兼容新旧接口字段"""
    dyn_type = item.get("type")
    if isinstance(dyn_type, int):
        return dyn_type == 1
    if isinstance(dyn_type, str):
        return dyn_type.upper() == "DYNAMIC_TYPE_FORWARD"
    return bool(item.get("orig"))


def _get_forward_origin_id(item: dict) -> str:
    """提取转发动态对应的原动态 ID，无法识别时返回空字符串"""
    orig = item.get("orig")
    if not isinstance(orig, dict):
        return ""
    for key in ("id_str", "id"):
        value = orig.get(key)
        if value:
            return str(value)
    basic = orig.get("basic")
    if isinstance(basic, dict):
        rid = basic.get("rid_str") or basic.get("rid")
        if rid:
            return str(rid)
    return ""


async def fetch_own_dynamics(
    uid: int,
    client: BiliClient,
    days: int | None = 30,
    page_delay: float = 0.0,
    forwards_only: bool = False,
    limit: int | None = None,
    exclude_ids: set | None = None,
    include_origin: bool = False,
) -> list:
    """获取自己账号中指定天数前的旧动态

    Args:
        uid: 自己的 UID
        client: B站 API 客户端
        days: 获取 N 天前的动态；None 表示不按时间过滤
        page_delay: 分页请求间隔（秒）
        forwards_only: 是否只返回转发动态
        limit: 最多返回的条数；None 或 <=0 表示不限制
        exclude_ids: 需要跳过的动态 ID 集合
        include_origin: 是否在结果中包含转发原动态 ID

    Returns:
        list[dict]: 旧动态列表，每项包含 dynamic_id, timestamp, content_summary
    """
    cutoff_ts = (
        None
        if days is None
        else int((datetime.now() - timedelta(days=days)).timestamp())
    )
    old_dynamics = []
    offset = None
    pn = 1
    label = "旧转发" if forwards_only else "旧动态"

    while True:
        result = await client.get_user_feed_page(uid, offset=offset)

        items = result.get("items", [])
        if not items:
            break

        for item in items:
            dyn_id_str = item.get("id_str", "")
            if not dyn_id_str:
                continue
            if exclude_ids and dyn_id_str in exclude_ids:
                continue
            if forwards_only and not _is_forward_dynamic(item):
                continue

            modules = item.get("modules", {}) or {}
            author = modules.get("module_author", {}) or {}
            pub_ts = author.get("pub_ts", "0")
            timestamp = int(pub_ts) if pub_ts else 0

            if cutoff_ts is None or timestamp < cutoff_ts:
                content_summary = extract_text_from_feed_item(item)[:50]
                record = {
                    "dynamic_id": dyn_id_str,
                    "timestamp": timestamp,
                    "content_summary": content_summary,
                }
                if include_origin:
                    record["origin_id"] = _get_forward_origin_id(item)
                old_dynamics.append(record)
                if limit is not None and limit > 0 and len(old_dynamics) >= limit:
                    print(f"  已达到单次上限 {limit} 条，停止继续扫描")
                    return old_dynamics

        if not result.get("has_more"):
            break
        new_offset = result.get("offset")
        if new_offset is None:
            break
        offset = new_offset
        pn += 1
        if pn % 10 == 0 or old_dynamics:
            print(f"  已扫描 {pn} 页, 找到 {len(old_dynamics)} 条{label}...")
        if page_delay > 0:
            await asyncio.sleep(random.uniform(page_delay, page_delay * 1.5))

    return old_dynamics
