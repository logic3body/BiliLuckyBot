"""
通知检测模块 - 检测是否中奖
"""

import asyncio
import json
import random
from datetime import datetime

from bilibili_api import Credential

from .bili_client import BiliClient, BiliStopTaskError
from .config_loader import load_config
from .redact import sanitize_error
from .utils import serverchan_push, log_winning, load_notified_winnings, add_notified_winning

PRIVATE_MESSAGE_LOOKBACK_HOURS = 168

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
PRIVATE_PROMO_MARKERS = (
    "立即下载", "前往下载", "下载>>", "火爆公测", "公测", "开服",
    "游戏体验", "http://", "https://", "b23.tv", "福利免费领取",
    "充值", "礼包码", "优惠券", "折扣",
)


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


def extract_private_message_text(message: dict) -> str:
    """从私信消息 JSON 中提取可读文本"""
    raw = message.get("content")
    if not isinstance(raw, str):
        return ""
    try:
        data = json.loads(raw)
    except (TypeError, ValueError, json.JSONDecodeError):
        return raw
    if not isinstance(data, dict):
        return raw
    parts = []
    for key in ("content", "text", "title", "desc", "description", "summary"):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            parts.append(value.strip())
    return "\n".join(dict.fromkeys(parts)) if parts else raw


def is_promotional_private_message(text: str) -> bool:
    """识别游戏/商品推广类私信，避免把“恭喜抽中专属礼”当抽奖中奖"""
    hits = sum(1 for marker in PRIVATE_PROMO_MARKERS if marker in (text or ""))
    return hits >= 2


def _private_message_id(message: dict, talker_id) -> str:
    msg_key = message.get("msg_key") or message.get("msg_seqno")
    if msg_key:
        return f"dm:{msg_key}"
    return f"dm:{talker_id}:{message.get('timestamp', 0)}"


async def _check_private_message_winnings(
    client: BiliClient,
    keywords: list | None,
    notified_ids: set,
    lookback_hours: int = PRIVATE_MESSAGE_LOOKBACK_HOURS,
) -> list:
    """扫描最近私信会话中疑似中奖的消息"""
    results = []
    cutoff = datetime.now().timestamp() - lookback_hours * 3600
    sessions = await client.get_private_sessions(session_type=1)
    session_list = sessions.get("session_list") if isinstance(sessions, dict) else None
    if not isinstance(session_list, list):
        return results

    for session_item in session_list:
        if not isinstance(session_item, dict):
            continue
        talker_id = session_item.get("talker_id")
        if not talker_id:
            continue
        session_type = int(session_item.get("session_type") or 1)
        last_msg = session_item.get("last_msg")
        last_msg = last_msg if isinstance(last_msg, dict) else {}
        try:
            last_ts = int(last_msg.get("timestamp") or 0)
        except (TypeError, ValueError):
            last_ts = 0
        if not last_ts:
            try:
                last_ts = int(session_item.get("session_ts") or 0) // 1_000_000
            except (TypeError, ValueError):
                last_ts = 0
        if last_ts and last_ts < cutoff:
            continue

        try:
            payload = await client.get_private_messages(
                talker_id,
                session_type=session_type,
            )
        except BiliStopTaskError:
            raise
        except Exception as e:
            print(f"获取私信会话 {talker_id} 失败: {sanitize_error(e)}")
            continue
        messages = payload.get("messages") if isinstance(payload, dict) else None
        if not isinstance(messages, list):
            continue
        for message in messages:
            if not isinstance(message, dict):
                continue
            sender_uid = message.get("sender_uid")
            try:
                from_talker = int(sender_uid) == int(talker_id)
            except (TypeError, ValueError):
                from_talker = False
            if not from_talker:
                continue
            try:
                msg_ts = int(message.get("timestamp") or 0)
            except (TypeError, ValueError):
                msg_ts = 0
            if msg_ts and msg_ts < cutoff:
                continue
            content = extract_private_message_text(message)
            if not content or is_promotional_private_message(content):
                continue
            msg_id = _private_message_id(message, talker_id)
            if msg_id in notified_ids:
                continue
            keyword, confidence = classify_winning_content(content, keywords)
            if not keyword:
                continue
            notified_ids.add(msg_id)
            results.append({
                "id": msg_id,
                "source": f"私信 UID {talker_id}",
                "content": content,
                "url": f"https://message.bilibili.com/#/whisper/mid{talker_id}",
                "time": (
                    datetime.fromtimestamp(msg_ts).strftime("%Y-%m-%d %H:%M:%S")
                    if msg_ts else ""
                ),
                "keyword": keyword,
                "confidence": confidence,
            })
        await asyncio.sleep(random.uniform(1.0, 2.0))
    return results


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

    client = BiliClient(credential)

    try:
        # 获取 @我的通知
        notifications = await client.get_at_notifications()

        # 遍历通知
        items = notifications.get("items", [])
        for item in items:
            # 获取通知 ID
            item_id = item.get("id")
            if item_id and str(item_id) in notified_ids:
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

    try:
        results.extend(
            await _check_private_message_winnings(
                client, keywords, notified_ids
            )
        )
    except BiliStopTaskError:
        raise
    except Exception as e:
        print(f"检查私信通知失败: {sanitize_error(e)}")

    return results


def mark_notified_winnings(results: list):
    """在通知成功送达后记录已通知的中奖消息"""
    for item in results:
        item_id = item.get("id")
        if item_id:
            add_notified_winning(str(item_id))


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
