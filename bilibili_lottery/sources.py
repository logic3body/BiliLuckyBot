"""动态来源：从 UP 主、关注流和旧动态中获取抽奖候选数据"""

import asyncio
import random
import time
from datetime import datetime, timedelta

from .bili_client import BiliClient
from .utils import load_crawled_ids, save_crawled_ids

LOTTERY_DETECT_KEYWORDS = [
    "抽奖", "抽送", "抽一位", "抽两位", "抽二位",
    "抽1位", "抽2位", "抽3位", "抽4位", "抽5位",
    "抽6位", "抽7位", "抽8位", "抽9位", "抽10位",
    "抽一名", "抽两名",
]


def get_publish_timestamp(opus_info: dict) -> int:
    """从 opus_info 中提取动态的发布时间戳"""
    modules = opus_info.get("item", {}).get("modules", {})

    if isinstance(modules, dict):
        return int(modules.get("module_author", {}).get("pub_ts", 0))

    if isinstance(modules, list):
        for mod in modules:
            if mod.get("module_type") == "MODULE_TYPE_AUTHOR":
                return int(mod.get("module_author", {}).get("pub_ts", 0))

    return 0


def extract_text_from_feed_item(item: dict) -> str:
    """从 get_dynamic_page_info 返回的 item dict 中提取文字内容

    文字可能在两个位置：
    1. desc.rich_text_nodes（纯文字动态）
    2. major.opus.summary.text（opus 格式动态）
    """
    modules = item.get("modules")
    if not isinstance(modules, dict):
        return ""
    dyn_mod = modules.get("module_dynamic")
    if not isinstance(dyn_mod, dict):
        return ""

    texts = []

    desc = dyn_mod.get("desc")
    if isinstance(desc, dict):
        nodes = desc.get("rich_text_nodes", [])
        for node in nodes:
            if isinstance(node, dict):
                t = node.get("text", "")
                if t:
                    texts.append(t)

    major = dyn_mod.get("major")
    if isinstance(major, dict) and major.get("type") == "MAJOR_TYPE_OPUS":
        opus = major.get("opus")
        if isinstance(opus, dict):
            summary = opus.get("summary")
            if isinstance(summary, dict):
                t = summary.get("text", "")
                if t:
                    texts.append(t)

    return "".join(texts)


def extract_author_from_feed_item(item: dict) -> tuple:
    """从 item dict 提取作者信息，返回 (name, mid)"""
    modules = item.get("modules")
    if not isinstance(modules, dict):
        return ("", 0)
    author = modules.get("module_author")
    if not isinstance(author, dict):
        return ("", 0)
    return (author.get("name", ""), author.get("mid", 0))


def is_lottery_text(text: str) -> bool:
    """判断文字是否包含抽奖相关关键词"""
    if not text:
        return False
    for kw in LOTTERY_DETECT_KEYWORDS:
        if kw in text:
            return True
    return False


def extract_dynamic_content(info: dict) -> str:
    """从单条动态详情中提取文字内容"""
    if not isinstance(info, dict):
        return ""

    if "item" in info:
        modules = info.get("item", {}).get("modules", {})
    else:
        modules = info.get("modules", {})

    texts = []

    if isinstance(modules, dict):
        mod_dyn = modules.get("module_dynamic", {}) or {}
        desc = mod_dyn.get("desc")
        if isinstance(desc, dict):
            for node in desc.get("rich_text_nodes", []):
                if isinstance(node, dict):
                    texts.append(node.get("text", ""))
        major = mod_dyn.get("major")
        if isinstance(major, dict):
            opus = major.get("opus")
            if isinstance(opus, dict):
                summary = opus.get("summary") or {}
                text = summary.get("text", "")
                if text:
                    texts.append(text)
        return "".join(texts)

    if isinstance(modules, list):
        for mod in modules:
            if not isinstance(mod, dict):
                continue
            if mod.get("module_type") != "MODULE_TYPE_CONTENT":
                continue
            content = mod.get("module_content", {}) or {}
            for para in content.get("paragraphs", []):
                text_nodes = (para.get("text") or {}).get("nodes", [])
                for node in text_nodes:
                    if node.get("type") == "TEXT_NODE_TYPE_WORD":
                        texts.append(node.get("word", {}).get("words", ""))
        return "".join(texts)

    return ""


def extract_author_uid_from_dynamic_info(info: dict) -> int:
    """从单条动态详情中提取作者 UID"""
    if not isinstance(info, dict):
        return 0

    if "item" in info:
        modules = info.get("item", {}).get("modules", {})
    else:
        modules = info.get("modules", {})

    if isinstance(modules, dict):
        author = modules.get("module_author") or {}
        if not isinstance(author, dict):
            return 0
        mid = author.get("mid", 0)
        if mid:
            return mid
        user_info = author.get("user") or {}
        return user_info.get("mid", 0)

    if isinstance(modules, list):
        for mod in modules:
            if not isinstance(mod, dict):
                continue
            author = mod.get("module_author")
            if isinstance(author, dict):
                return author.get("mid", 0) or (
                    (author.get("user") or {}).get("mid", 0)
                )

    return 0


async def fetch_up_dynamics(
    uid: int,
    client: BiliClient,
    limit: int = 20,
    max_age_hours: int = 168,
    skip_ids: set | None = None,
) -> list:
    """爬取指定 UP 主的最新动态，自动过滤过时和已处理动态

    Args:
        uid: UP 主 UID
        client: B站 API 客户端
        limit: 每次最多处理多少条
        max_age_hours: 动态最大时效（小时），超过此时间的跳过
        skip_ids: 要跳过的动态 ID 集合（如已参与记录），
                  传入后取代 crawled_ids 作为去重依据
    """
    crawled_ids = load_crawled_ids()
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
            print(f"获取动态详情失败: {e}")
            continue

    if new_ids:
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
            if not dyn_id or dyn_id in skip_ids:
                continue

            author_name, author_uid = extract_author_from_feed_item(item)
            if author_uid and author_uid in exclude_uids:
                continue
            if not author_uid:
                continue

            text = extract_text_from_feed_item(item)
            if not is_lottery_text(text):
                continue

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
        if new_offset is None:
            break
        offset = new_offset

    print(f"  已扫描 {total_checked} 条（{page} 页）")
    if candidates:
        print(f"  筛选出 {len(candidates)} 条抽奖动态")
    return candidates


async def fetch_own_dynamics(
    uid: int,
    client: BiliClient,
    days: int = 30,
) -> list:
    """获取自己账号中指定天数前的旧动态

    Args:
        uid: 自己的 UID
        client: B站 API 客户端
        days: 删除 N 天前的动态

    Returns:
        list[dict]: 旧动态列表，每项包含 dynamic_id, timestamp, content_summary
    """
    cutoff_ts = int((datetime.now() - timedelta(days=days)).timestamp())
    old_dynamics = []
    offset = None
    pn = 1

    while True:
        result = await client.get_user_feed_page(uid, offset=offset)

        items = result.get("items", [])
        if not items:
            break

        for item in items:
            dyn_id_str = item.get("id_str", "")
            if not dyn_id_str:
                continue

            modules = item.get("modules", {}) or {}
            author = modules.get("module_author", {}) or {}
            pub_ts = author.get("pub_ts", "0")
            timestamp = int(pub_ts) if pub_ts else 0

            if timestamp < cutoff_ts:
                content_summary = extract_text_from_feed_item(item)[:50]
                old_dynamics.append({
                    "dynamic_id": dyn_id_str,
                    "timestamp": timestamp,
                    "content_summary": content_summary,
                })

        if not result.get("has_more"):
            break
        new_offset = result.get("offset")
        if new_offset is None:
            break
        offset = new_offset
        pn += 1
        if pn % 10 == 0 or old_dynamics:
            print(f"  已扫描 {pn} 页, 找到 {len(old_dynamics)} 条旧动态...")

    return old_dynamics
