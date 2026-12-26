"""关注动态流抽奖命令"""

import asyncio
import random

from .bili_client import BiliClient, BiliStopTaskError
from .config_loader import load_config
from .parser import parse_forward_requirements
from .participant import participate_forward_lottery
from .redact import sanitize_error
from .sources import FollowFeedSource
from .state import StateStore
from .utils import COMMENT_PRESETS, ensure_credential, log_action


def _get_state() -> StateStore:
    store = StateStore()
    store.import_legacy()
    store.import_legacy_crawled_ids()
    return store


async def cmd_follow():
    """处理关注动态流中的抽奖"""
    try:
        user_config = load_config()
    except ModuleNotFoundError:
        print("请先创建 config.py 文件")
        return

    cred = await ensure_credential()
    client = BiliClient(cred)

    # 获取自己的 UID
    self_info = await client.get_self_info()
    self_uid = self_info["mid"]

    # 排除自己、抽奖汇总号（含平铺汇总号）以及配置中额外的 UID
    exclude_uids = {self_uid, user_config.TARGET_UID}
    for attr in ("TARGET_UIDS", "FLAT_FORWARD_UIDS", "EXCLUDE_UIDS"):
        exclude_uids.update(getattr(user_config, attr, []) or [])

    # 扫描条数配置
    scan_limit = getattr(user_config, "FOLLOW_SCAN_LIMIT", 500)

    store = _get_state()

    print("正在扫描关注动态流...")
    source = FollowFeedSource()
    fetched = await source.fetch(
        client,
        limit=scan_limit,
        skip_ids=store.skip_ids(),
        exclude_uids=exclude_uids,
    )
    candidates = fetched.candidates

    if not candidates:
        print("没有找到抽奖动态")
        return

    print(f"将参与 {len(candidates)} 条抽奖动态\n")

    for i, c in enumerate(candidates, 1):
        dyn_id = c.dyn_id
        if not store.should_process(dyn_id):
            continue

        print(f"[{i}/{len(candidates)}] {c.author_name}: ", end="")
        print(f"{c.content[:80]}...")

        try:
            requirements = parse_forward_requirements(
                c.content, require_match=True
            )
        except ValueError as e:
            reason = sanitize_error(e)
            print(f"  跳过: {reason}")
            store.mark_skipped(
                dyn_id, reason=reason, action="follow",
                author_uid=c.author_uid, url=c.url
            )
            continue

        try:
            print(f"  解析要求: {requirements}")

            random_comment = random.choice(COMMENT_PRESETS)
            result = await participate_forward_lottery(
                dyn_id, c.author_uid, requirements, cred,
                comment_content=random_comment,
                completed_actions=store.get_completed_actions(dyn_id),
                on_action_success=lambda action, dyn_id=dyn_id: store.mark_action_completed(dyn_id, action),
            )
            print(f"  结果: {result}")

            store.mark_participated(
                dyn_id, action="follow", author_uid=c.author_uid, url=c.url
            )

        except BiliStopTaskError:
            raise
        except Exception as e:
            print(f"  处理失败: {sanitize_error(e)}")
            log_action("process_follow", dyn_id, c.author_uid, "failed", str(e))
            store.mark_failed(
                dyn_id, str(e), action="follow",
                author_uid=c.author_uid, url=c.url
            )

        await asyncio.sleep(random.uniform(5, 10))

    print(f"\n关注动态流处理完成")
