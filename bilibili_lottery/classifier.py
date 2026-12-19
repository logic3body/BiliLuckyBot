"""
抽奖分类模块
"""

import re

from .normalize import (
    extract_author_uid as _extract_author_uid,
    extract_text,
    iter_content_blocks,
)
from .paths import CLASSIFIED_DIR
from .utils import atomic_write_json

CATEGORY_NAMES = ("转发抽奖", "充电抽奖", "预约抽奖", "互动抽奖")
CATEGORY_TO_KIND = {
    "转发抽奖": "forward",
    "充电抽奖": "charge",
    "预约抽奖": "subscribe",
    "互动抽奖": "interact",
}
CATEGORY_ALIASES = {
    "转发抽奖": "转发抽奖",
    "转发": "转发抽奖",
    "充电抽奖": "充电抽奖",
    "充电": "充电抽奖",
    "预约抽奖": "预约抽奖",
    "预约": "预约抽奖",
    "互动抽奖": "互动抽奖",
    "互动": "互动抽奖",
}


def _match_category(text: str) -> str:
    cleaned = re.sub(r"[\s【】\[\]（）()：:·•\-—]+", "", text or "")
    return CATEGORY_ALIASES.get(cleaned, "")


def get_card_id(card_data: dict) -> str:
    """从卡片数据中获取动态 ID（支持新旧两种格式）"""
    # 新格式：直接有 id 字段
    if "id" in card_data:
        return str(card_data["id"])
    # 旧格式
    return str(card_data.get("all_dyn_id") or card_data.get("dynamic_id") or "")


def parse_classified_prizes(opus_info: dict) -> dict:
    """解析 opus 信息，按分类提取奖品链接（兼容新旧结构）"""
    categories = {name: [] for name in CATEGORY_NAMES}
    current_cat = None

    for block in iter_content_blocks(opus_info):
        if block["heading_eligible"]:
            matched = _match_category(block["text"])
            if matched:
                current_cat = matched
                continue

        if current_cat is None:
            continue

        for link in block["links"]:
            if link["url"]:
                categories[current_cat].append({
                    "name": link["name"],
                    "url": link["url"],
                })

    return categories


def save_classified_prizes(categories: dict):
    """保存分类后的奖品到 JSON 文件"""
    for cat_name, items in categories.items():
        if not items:
            continue
        file_path = CLASSIFIED_DIR / f"{cat_name.replace('抽奖', '')}.json"
        atomic_write_json(file_path, items)


def get_opus_id(opus_info: dict) -> str:
    """从 opus 或动态流条目中获取动态 ID"""
    if not isinstance(opus_info, dict):
        return ""
    item = opus_info.get("item")
    item = item if isinstance(item, dict) else opus_info
    basic = item.get("basic")
    basic = basic if isinstance(basic, dict) else {}
    top_basic = opus_info.get("basic")
    top_basic = top_basic if isinstance(top_basic, dict) else {}
    return str(
        item.get("id_str")
        or item.get("id")
        or basic.get("dynamic_id_str")
        or opus_info.get("id_str")
        or top_basic.get("dynamic_id_str")
        or ""
    )


def extract_author_uid(opus_info: dict) -> int:
    """从 opus info 中提取作者 UID"""
    return _extract_author_uid(opus_info)


def extract_opus_content(opus_info: dict) -> str:
    """从 opus info 中提取文字内容"""
    return extract_text(opus_info)


def classify_dynamics(dynamics: list) -> dict:
    """从动态列表中分类抽奖类型，提取每个分类下的具体抽奖链接

    Returns:
        dict: {"forward": [], "charge": [], "subscribe": [], "interact": []}
    """
    result = {
        "forward": [],
        "charge": [],
        "subscribe": [],
        "interact": [],
    }

    for opus_info in dynamics:
        # 提取作者 UID
        author_uid = extract_author_uid(opus_info)

        categories = parse_classified_prizes(opus_info)
        for cat_name, items in categories.items():
            if items:
                cat_key = CATEGORY_TO_KIND.get(cat_name)
                if cat_key:
                    # 为每个项目添加作者 UID
                    for item in items:
                        item["author_uid"] = author_uid
                    result[cat_key].extend(items)

    return result