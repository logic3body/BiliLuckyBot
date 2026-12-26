"""
内容解析模块
"""

import re

from bs4 import BeautifulSoup

from .normalize import iter_content_blocks


def extract_dynamic_id(url: str) -> str:
    """从 URL 中提取动态 ID"""
    match = re.search(r'/(\d+)', url)
    if match:
        return match.group(1)
    return ""


def extract_opus_links(opus_info: dict) -> list:
    """从 opus_info 中提取所有抽奖相关链接

    适用于无分类的汇总账号动态（如 你的抽奖工具人），
    直接从内容中提取所有 bilibili 动态/opus 链接。

    Args:
        opus_info: opus.get_info() 返回的数据

    Returns:
        list[dict]: [{"name": str, "url": str}, ...]
    """
    items = []
    seen_urls = set()
    for block in iter_content_blocks(opus_info):
        for link in block["links"]:
            url = link["url"]
            if not url:
                continue
            if not re.search(r'(t\.bilibili\.com/|bilibili\.com/opus/)', url):
                continue
            if url in seen_urls:
                continue
            seen_urls.add(url)
            clean_url = url.split("?")[0] if "?" in url else url
            items.append({
                "name": link["name"],
                "url": clean_url,
            })

    return items


def parse_opus_page_links(html: str) -> list:
    """从 opus 页面 HTML 正文中提取动态链接"""
    if not html:
        return []
    soup = BeautifulSoup(html, "lxml")
    content = soup.select_one(".opus-module-content")
    if content is None:
        return []

    items = []
    seen_ids = set()
    for anchor in content.find_all("a", href=True):
        href = str(anchor.get("href") or "").strip()
        if href.startswith("//"):
            href = "https:" + href
        match = re.search(
            r"(?:t\.bilibili\.com/|bilibili\.com/opus/)(\d+)",
            href,
        )
        if not match:
            continue
        dyn_id = match.group(1)
        if dyn_id in seen_ids:
            continue
        seen_ids.add(dyn_id)
        name = anchor.get_text(" ", strip=True).replace("\u200b", "").strip()
        items.append({
            "name": name,
            "url": href.split("?")[0],
        })
    return items


_ACTION_SEP = r"[\s+＋/、]+"
_SHORTHAND_ACTIONS = {
    "转": "repost",
    "卷": "repost",
    "关": "follow",
    "管": "follow",
    "评": "comment",
    "平": "comment",
    "瓶": "comment",
    "赞": "like",
}
_SHORTHAND_RUN_RE = re.compile(
    r"[转卷](?:[\s+＋/、]*(?:转|卷|关|管|评|平|瓶|赞))+"
)
_COMMENT_SECTION_ACTION_RE = re.compile(
    r"评论区(?:里|内)?\s*(?:"
    r"随机(?:抽|揪|选|挑|送)?|"
    r"抽(?:取|出|奖)?|揪|选(?:取|出)?|挑(?:选|出)?|抓|"
    r"集合|报名|参与|打卡|蹲|"
    r"来(?:交|参与|抽|领|留|说|聊)"
    r")"
)
_COMMENT_SECTION_POOL_RE = re.compile(
    r"(?:抽(?:取|出)?|揪|选(?:取|出)?|挑(?:选|出)?)"
    r"[^。！？!?\n]{0,20}评论区的?"
    r"(?:幸运|网友|粉丝|小伙伴|观众|用户|宝子|朋友|一位)"
)

# 抽奖帖常见的 emoji 动作缩写：👍点赞、💬评论、♻转发、🐷关注
_EMOJI_ACTIONS = {
    "👍": "like",
    "❤": "like",
    "💬": "comment",
    "♻": "repost",
    "🔁": "repost",
    "🔄": "repost",
}
_FOLLOW_EMOJI_RE = re.compile(
    r"关\s*[🐷🐖🐽]|(?:^|[\s+＋/、])[🐷🐖](?=[\s+＋/、]|$)"
)


def _mark_shorthand_actions(text: str, requirements: dict) -> None:
    """识别“转关评”“卷+瓶”“卷管赞平”等连写缩写"""
    for match in _SHORTHAND_RUN_RE.finditer(text):
        compact = re.sub(r"[\s+＋/、]+", "", match.group(0))
        for char in compact:
            action = _SHORTHAND_ACTIONS.get(char)
            if action:
                requirements[action] = True


def _has_action_pair(text: str, char: str) -> bool:
    """检测“转+评”“【关转】”这类简写组合，避免误伤普通文字"""
    others = "".join(c for c in "转评赞关" if c != char)
    forward = rf"{char}{_ACTION_SEP}[{others}]"
    backward = rf"[{others}]{_ACTION_SEP}{char}"
    if re.search(forward, text) or re.search(backward, text):
        return True

    for chunk in re.findall(r"[【\[（(]([^】\]）)]*)[】\]）)]", text):
        compact = re.sub(r"[\s+＋/、]+", "", chunk)
        if re.search(rf"{char}[{others}]|[{others}]{char}", compact):
            return True
    return False


def parse_forward_requirements(text: str, require_match: bool = False) -> dict:
    """
    从转发抽奖的文字要求中解析需要执行的操作

    Args:
        text: 抽奖要求的文字内容
        require_match: 为 True 时，如果一个操作都未识别则抛出异常

    Returns:
        dict: {"follow": bool, "repost": bool, "comment": bool, "like": bool}
    """
    requirements = {
        "follow": False,
        "repost": False,
        "comment": False,
        "like": False,
    }
    raw_text = text or ""
    cleaned = re.sub(r"评论区", "", raw_text)

    # 检测关注
    if (
        "关注" in cleaned
        or _has_action_pair(cleaned, "关")
        or _FOLLOW_EMOJI_RE.search(raw_text)
    ):
        requirements["follow"] = True

    # 检测转发
    if "转发" in cleaned or _has_action_pair(cleaned, "转"):
        requirements["repost"] = True

    # 检测评论（包含“评论区随机抽”等从评论区抽取的表述）
    if (
        "评论" in cleaned
        or _has_action_pair(cleaned, "评")
        or _COMMENT_SECTION_ACTION_RE.search(raw_text)
        or _COMMENT_SECTION_POOL_RE.search(raw_text)
    ):
        requirements["comment"] = True

    # 检测点赞
    if "点赞" in cleaned or _has_action_pair(cleaned, "赞"):
        requirements["like"] = True

    _mark_shorthand_actions(cleaned, requirements)

    for emoji, action in _EMOJI_ACTIONS.items():
        if emoji in raw_text:
            requirements[action] = True

    if require_match and not any(requirements.values()):
        snippet = (text or "")[:80]
        raise ValueError(f"未解析到任何参与要求，内容格式可能已变化: {snippet!r}")

    return requirements
