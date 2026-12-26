"""
抽奖参与模块
"""

import asyncio
import random

from bilibili_api import Credential

from .bili_client import BiliClient, BiliStopTaskError
from .redact import sanitize_error
from .utils import log_action


async def follow_user(uid: int, credential: Credential, max_retries: int = 3) -> bool:
    """关注用户，返回是否成功（已关注也算成功）"""
    client = BiliClient(credential, max_retries=max_retries)
    try:
        newly_followed = await client.follow_user(uid)
    except Exception as e:
        log_action("follow", "", uid, "failed", str(e))
        raise

    if newly_followed:
        log_action("follow", "", uid, "success")
    else:
        log_action("follow", "", uid, "success", "already_followed")
    return True


async def repost_dynamic(
    dynamic_id: str,
    credential: Credential,
    max_retries: int = 3,
) -> bool:
    """转发动态"""
    client = BiliClient(credential, max_retries=max_retries)
    try:
        await client.repost_dynamic(dynamic_id)
    except Exception as e:
        log_action("repost", dynamic_id, None, "failed", str(e))
        raise
    log_action("repost", dynamic_id, None, "success")
    return True


async def comment_dynamic(
    dynamic_id: str,
    content: str,
    credential: Credential,
    max_retries: int = 3,
) -> bool:
    """评论动态"""
    client = BiliClient(credential, max_retries=max_retries)
    try:
        await client.comment_dynamic(dynamic_id, content)
    except Exception as e:
        log_action("comment", dynamic_id, None, "failed", str(e))
        raise
    log_action("comment", dynamic_id, None, "success")
    return True


async def like_dynamic(
    dynamic_id: str,
    credential: Credential,
    max_retries: int = 3,
) -> bool:
    """点赞动态"""
    client = BiliClient(credential, max_retries=max_retries)
    try:
        await client.like_dynamic(dynamic_id)
    except Exception as e:
        log_action("like", dynamic_id, None, "failed", str(e))
        raise
    log_action("like", dynamic_id, None, "success")
    return True


async def participate_forward_lottery(
    dynamic_id: str,
    uid: int,
    requirements: dict,
    credential: Credential,
    comment_content: str = "参与抽奖",
    completed_actions: set[str] | None = None,
    on_action_success=None,
):
    """
    参与转发抽奖

    Args:
        dynamic_id: 动态 ID
        uid: UP 主 UID
        requirements: 需要执行的操作 {"follow": bool, "repost": bool, "comment": bool, "like": bool}
        credential: 登录凭证
        comment_content: 评论内容
        completed_actions: 已成功完成的动作集合，用于失败重试时跳过
        on_action_success: 单个动作成功后的回调，用于持久化幂等状态
    """
    results = {}
    completed = set(completed_actions or ())

    def mark_success(action: str):
        completed.add(action)
        if on_action_success is not None:
            on_action_success(action)

    # 1. 关注
    if requirements.get("follow"):
        if "follow" in completed:
            print(f"UP 主 {uid} 已关注，跳过")
            results["follow"] = True
        else:
            try:
                print(f"正在关注 UP 主 {uid}...")
                await follow_user(uid, credential)
            except BiliStopTaskError:
                raise
            except Exception as e:
                print(f"关注失败: {sanitize_error(e)}")
                results["follow"] = False
            else:
                print(f"关注完成")
                results["follow"] = True
                mark_success("follow")
                await asyncio.sleep(random.uniform(2, 4))

    # 2. 转发
    if requirements.get("repost"):
        if "repost" in completed:
            print(f"动态 {dynamic_id} 已转发，跳过")
            results["repost"] = True
        else:
            try:
                print(f"正在转发动态 {dynamic_id}...")
                await repost_dynamic(dynamic_id, credential)
            except BiliStopTaskError:
                raise
            except Exception as e:
                print(f"转发失败: {sanitize_error(e)}")
                results["repost"] = False
            else:
                print(f"转发完成")
                results["repost"] = True
                mark_success("repost")
                await asyncio.sleep(random.uniform(3, 5))

    # 3. 评论
    if requirements.get("comment"):
        if "comment" in completed:
            print(f"动态 {dynamic_id} 已评论，跳过")
            results["comment"] = True
        else:
            try:
                print(f"正在评论动态 {dynamic_id}...")
                await comment_dynamic(dynamic_id, comment_content, credential)
            except BiliStopTaskError:
                raise
            except Exception as e:
                print(f"评论失败: {sanitize_error(e)}")
                results["comment"] = False
            else:
                print(f"评论完成")
                results["comment"] = True
                mark_success("comment")
                await asyncio.sleep(random.uniform(2, 4))

    # 4. 点赞
    if requirements.get("like"):
        if "like" in completed:
            print(f"动态 {dynamic_id} 已点赞，跳过")
            results["like"] = True
        else:
            try:
                print(f"正在点赞动态 {dynamic_id}...")
                await like_dynamic(dynamic_id, credential)
            except BiliStopTaskError:
                raise
            except Exception as e:
                print(f"点赞失败: {sanitize_error(e)}")
                results["like"] = False
            else:
                print(f"点赞完成")
                results["like"] = True
                mark_success("like")

    failed_required = [
        action
        for action, required in requirements.items()
        if required and not results.get(action)
    ]
    if failed_required:
        raise RuntimeError(
            f"抽奖必要操作未全部成功: {', '.join(failed_required)}"
        )

    return results


async def participate_interactive_lottery(
    dynamic_id: str,
    uid: int,
    credential: Credential,
    completed_actions: set[str] | None = None,
    on_action_success=None,
    requirements: dict | None = None,
):
    """
    参与互动抽奖（默认关注+转发；正文有额外要求时传入 requirements）
    """
    if requirements is None:
        requirements = {
            "follow": True,
            "repost": True,
            "comment": False,
            "like": False,
        }
    return await participate_forward_lottery(
        dynamic_id,
        uid,
        requirements,
        credential,
        completed_actions=completed_actions,
        on_action_success=on_action_success,
    )


# 普通评论模板（非抽奖相关）
NORMAL_COMMENTS = [
    "好看！",
    "不错不错",
    "支持一下",
    "有意思",
    "厉害了",
    "哈哈",
    "学到了",
    "感谢分享",
    "太棒了",
    "666",
    "涨知识了",
    "好活",
    "顶",
    "赞",
]


async def delete_dynamic(
    dynamic_id: str,
    credential: Credential,
    max_retries: int = 3,
) -> bool:
    """删除动态，返回是否成功"""
    client = BiliClient(credential, max_retries=max_retries)
    try:
        await client.delete_dynamic(dynamic_id)
    except Exception as e:
        log_action("delete", dynamic_id, None, "failed", str(e))
        raise
    log_action("delete", dynamic_id, None, "success")
    return True


async def random_interact_hot(dynamic_id: str, credential: Credential, actions: list = None):
    """
    随机转发热门动态（模拟正常用户行为）

    Args:
        dynamic_id: 动态 ID
        credential: 登录凭证
        actions: 可选的操作列表，默认 ["repost"]

    Returns:
        dict: 操作结果
    """
    if actions is None:
        actions = ["repost"]

    results = {}

    # 随机决定执行哪些操作
    selected_actions = random.sample(actions, min(random.randint(1, 2), len(actions)))

    if "like" in selected_actions:
        try:
            print(f"  点赞动态 {dynamic_id}...")
            await like_dynamic(dynamic_id, credential)
            results["like"] = True
            await asyncio.sleep(random.uniform(1, 3))
        except BiliStopTaskError:
            raise
        except Exception as e:
            print(f"  点赞失败: {sanitize_error(e)}")
            results["like"] = False

    if "comment" in selected_actions:
        try:
            comment = random.choice(NORMAL_COMMENTS)
            print(f"  评论动态 {dynamic_id}: {comment}")
            await comment_dynamic(dynamic_id, comment, credential)
            results["comment"] = True
            await asyncio.sleep(random.uniform(1, 3))
        except BiliStopTaskError:
            raise
        except Exception as e:
            print(f"  评论失败: {sanitize_error(e)}")
            results["comment"] = False

    if "repost" in selected_actions:
        try:
            print(f"  转发动态 {dynamic_id}...")
            await repost_dynamic(dynamic_id, credential)
            results["repost"] = True
        except BiliStopTaskError:
            raise
        except Exception as e:
            print(f"  转发失败: {sanitize_error(e)}")
            results["repost"] = False

    return results
