"""
通知检测模块 - 检测是否中奖
"""

import asyncio
import json
from datetime import datetime

from bilibili_api import Credential

from .bili_client import BiliClient, BiliStopTaskError
from .config_loader import load_config
from .redact import sanitize_error
from .utils import serverchan_push, log_winning, load_notified_winnings, add_notified_winning

LOTTERY_KEYWORDS = ["恭喜", "中奖", "获奖", "抽中"]
STRONG_WINNING_KEYWORDS = ["中奖", "获奖", "抽中", "中选"]
WEAK_WINNING_KEYWORDS = ["恭喜", "好运", "幸运"]
WINNING_CONTEXT_KEYWORDS = [
    "抽奖", "奖品", "领取", "收货", "地址", "私信",
    "兑换", "兑奖", "会员", "红包", "礼物", "名单",
]
NEGATIVE_WINNING_KEYWORDS = [
    "未中奖", "没中奖", "没有中奖", "不中奖",
    "未获奖", "没获奖", "未抽中", "没抽中",
    "取消中奖", "无法中奖",
]


def classify_winning_content(
    content: str,
    keywords: list | None = None,
) -> tuple[str | None, str]:
    """判断通知内容是否像中奖消息，返回 (命中关键词, 置信度)

    - 明确否定词直接排除，避免把“未中奖”误判
    - 强关键词直接命中
    - 弱关键词需要同时出现抽奖上下文
    """
    text = content or ""
    if any(word in text for word in NEGATIVE_WINNING_KEYWORDS):
        return None, ""

    if keywords is not None:
        for kw in keywords:
            if kw and kw in text:
                return kw, "high"
        return None, ""

    for kw in STRONG_WINNING_KEYWORDS:
        if kw in text:
            return kw, "high"

    if any(kw in text for kw in WEAK_WINNING_KEYWORDS) and any(
        ctx in text for ctx in WINNING_CONTEXT_KEYWORDS
    ):
        for kw in WEAK_WINNING_KEYWORDS:
            if kw in text:
                return kw, "medium"

    return None, ""


async def check_cookie_valid(credential: Credential) -> bool:
    """
    检查 Cookie 是否有效

    Args:
        credential: 登录凭证

    Returns:
        bool: Cookie 是否有效
    """
    return await BiliClient(credential).check_cookie_valid()


async def check_lottery_winning(
    credential: Credential,
    keywords: list | None = None,
) -> list:
    """
    检查 @我 通知列表，返回可能中奖的通知（仅返回未推送过的）

    Args:
        credential: 登录凭证
        keywords: 自定义强关键词列表；默认使用内置分级规则

    Returns:
        list: 可能中奖的通知列表（仅新通知）
    """
    results = []
    notified_ids = load_notified_winnings()

    try:
        # 获取 @我的通知
        notifications = await BiliClient(credential).get_at_notifications()

        # 遍历通知
        items = notifications.get("items", [])
        for item in items:
            # 获取通知 ID
            item_id = item.get("id")
            if item_id and item_id in notified_ids:
                continue  # 已推送过，跳过

            # 解析内容 - 来源于 item.source_content
            content = item.get("item", {}).get("source_content", "")
            source_url = item.get("item", {}).get("uri", "") or item.get("item", {}).get("native_uri", "")
            sender_name = item.get("user", {}).get("nickname", "未知")
            ctime = item.get("at_time", 0)

            keyword, confidence = classify_winning_content(content, keywords)
            if keyword:
                result = {
                    "id": item_id,
                    "source": sender_name,
                    "content": content,
                    "url": source_url,
                    "time": datetime.fromtimestamp(ctime).strftime("%Y-%m-%d %H:%M:%S") if ctime else "",
                    "keyword": keyword,
                    "confidence": confidence,
                }
                results.append(result)

    except BiliStopTaskError:
        raise
    except Exception as e:
        print(f"获取通知失败: {sanitize_error(e)}")
        raise

    return results


def mark_notified_winnings(results: list):
    """在通知成功送达后记录已通知的中奖消息"""
    for item in results:
        item_id = item.get("id")
        if item_id:
            add_notified_winning(item_id)


def print_winning_notifications(results: list):
    """打印中奖通知结果"""
    if not results:
        print("未检测到可能的中奖通知")
        return

    print(f"\n检测到 {len(results)} 条可能的中奖通知:\n")
    for i, item in enumerate(results, 1):
        print(f"=== 可能的中奖 {i} ===")
        print(f"- 来源: {item['source']}")
        print(f"- 内容: {item['content']}")
        print(f"- 链接: {item['url']}")
        print(f"- 时间: {item['time']}")
        print(f"- 命中关键词: {item['keyword']}（置信度 {item.get('confidence', 'unknown')}）")
        print("---")

    print()


async def main():
    """测试用主函数"""
    try:
        user_config = load_config()
    except ModuleNotFoundError:
        print("请先创建 config.py 文件")
        return

    from .utils import load_credential
    cred = Credential(**load_credential())

    print("正在检测通知...")
    results = await check_lottery_winning(cred)
    print_winning_notifications(results)


if __name__ == "__main__":
    asyncio.run(main())
