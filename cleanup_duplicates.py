"""
清理重复转发工具。

每个原始动态只保留最新的一条转发，删除多余的副本。
复用统一的分页限速扫描和批量删除逻辑，避免旧脚本无间隔翻页触发风控。

用法:
    python cleanup_duplicates.py
    python cleanup_duplicates.py --confirm
"""

import argparse
import asyncio
import random
from collections import defaultdict

from bilibili_lottery.bili_client import BiliClient, BiliStopTaskError
from bilibili_lottery.participant import delete_dynamic
from bilibili_lottery.redact import sanitize_error
from bilibili_lottery.sources import fetch_own_dynamics
from bilibili_lottery.utils import ensure_credential

BATCH_SIZE = 50
PAGE_DELAY = 1.2


async def collect_duplicate_targets(uid: int, client: BiliClient, days=None):
    """返回需要删除的重复转发动态列表及分组信息"""
    items = await fetch_own_dynamics(
        uid,
        client,
        days=days,
        page_delay=PAGE_DELAY,
        forwards_only=True,
        include_origin=True,
    )
    groups = defaultdict(list)
    for item in items:
        origin_id = item.get("origin_id") or ""
        if origin_id:
            groups[origin_id].append(item)

    duplicates = {
        origin_id: reposts
        for origin_id, reposts in groups.items()
        if len(reposts) > 1
    }
    to_delete = []
    for origin_id, reposts in sorted(duplicates.items()):
        ordered = sorted(
            reposts,
            key=lambda item: (
                item.get("timestamp", 0),
                int(item["dynamic_id"]),
            ),
        )
        keep = ordered[-1]
        print(
            f"  原始 {origin_id}: {len(reposts)} 次 -> "
            f"保留 {keep['dynamic_id']}, 删除 {len(ordered) - 1} 条"
        )
        for item in ordered[:-1]:
            to_delete.append(item["dynamic_id"])
    return to_delete


async def delete_duplicates(dynamic_ids: list[str], cred, confirm: bool) -> int:
    """按批次删除重复转发，返回失败数量"""
    if not dynamic_ids:
        print("没有重复转发，无需清理。")
        return 0

    print(f"\n共需删除 {len(dynamic_ids)} 条重复转发")
    if not confirm:
        print("输入 y 确认删除，其他输入取消。")
        try:
            answer = input("确认删除？(y/N): ").strip().lower()
        except EOFError:
            print("未检测到交互输入，已取消；请使用 --confirm 直接执行。")
            return 1
        if answer != "y":
            print("已取消")
            return 0

    success = 0
    failed = 0
    total = len(dynamic_ids)
    for start in range(0, total, BATCH_SIZE):
        batch = dynamic_ids[start:start + BATCH_SIZE]
        batch_no = start // BATCH_SIZE + 1
        print(f"\n--- 第 {batch_no} 批（{len(batch)} 条） ---")
        for i, dyn_id in enumerate(batch, 1):
            try:
                result = await delete_dynamic(dyn_id, cred)
            except BiliStopTaskError:
                raise
            except Exception as exc:
                print(f"[{i}/{len(batch)}] 删除 {dyn_id} 失败: {sanitize_error(exc)}")
                failed += 1
                print("本批出现失败，停止后续删除；稍后可重新运行继续清理。")
                print(f"完成: 成功 {success}, 失败 {failed}, 共 {total} 条")
                return failed
            if result:
                success += 1
                print(f"[{i}/{len(batch)}] 删除 {dyn_id} 成功")
            else:
                failed += 1
                print(f"[{i}/{len(batch)}] 删除 {dyn_id} 失败")
                print("本批出现失败，停止后续删除；稍后可重新运行继续清理。")
                print(f"完成: 成功 {success}, 失败 {failed}, 共 {total} 条")
                return failed
            await asyncio.sleep(random.uniform(0.3, 0.8))

        if start + BATCH_SIZE < total:
            print("等待后继续下一批...")
            await asyncio.sleep(random.uniform(3.0, 6.0))

    print(f"\n清理完成: 成功 {success}, 失败 {failed}, 共 {total} 条")
    return failed


async def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="清理重复转发动态")
    parser.add_argument("--days", type=int, default=None, help="只扫描 N 天前的转发")
    parser.add_argument("--confirm", action="store_true", help="不交互确认，直接删除")
    args = parser.parse_args(argv)

    cred = await ensure_credential()
    client = BiliClient(cred)
    try:
        self_info = await client.get_self_info()
        uid = self_info["mid"]
        nickname = self_info.get("name", "")
        print(f"当前账号: {nickname} (UID: {uid})")
        print("拉取自身转发动态并查找重复...")
        to_delete = await collect_duplicate_targets(uid, client, days=args.days)
        failed = await delete_duplicates(to_delete, cred, confirm=args.confirm)
    except BiliStopTaskError as exc:
        print(f"任务已停止: {sanitize_error(exc)}")
        return 1
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
