"""清理旧动态/旧转发命令"""

import asyncio
import json
import random
from datetime import datetime
from pathlib import Path

from .bili_client import BiliClient, BiliStopTaskError
from .config_loader import load_config
from .participant import delete_dynamic
from .paths import CLEAN_CHECKPOINT_FILE
from .redact import sanitize_error
from .sources import fetch_own_dynamics
from .utils import atomic_write_json, ensure_credential


def _load_clean_checkpoint(path: Path, uid: int):
    """读取清理断点，账号不匹配或数据损坏时返回 None"""
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"读取清理断点失败，将重新扫描: {sanitize_error(exc)}")
        return None
    if not isinstance(data, dict) or str(data.get("uid")) != str(uid):
        print("清理断点与当前账号不匹配，将重新扫描")
        return None
    pending = data.get("pending")
    if not isinstance(pending, list):
        return None
    cleaned = [
        item
        for item in pending
        if isinstance(item, dict) and item.get("dynamic_id")
    ]
    return cleaned or None


def _save_clean_checkpoint(
    path: Path,
    uid: int,
    days: int,
    forwards_only: bool,
    pending: list,
):
    """保存断点；没有剩余条目时删除断点文件"""
    if not pending:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return
    atomic_write_json(
        path,
        {
            "version": 1,
            "uid": uid,
            "days": days,
            "forwards_only": forwards_only,
            "pending": pending,
        },
    )


async def cmd_clean(
    days: int = 90,
    confirm: bool = False,
    forwards_only: bool = True,
    limit: int | None = 50,
    checkpoint_file: Path | None = None,
) -> int:
    """批量清理旧动态：一次扫描收集，分批删除并保存断点"""
    try:
        load_config()
    except ModuleNotFoundError:
        print("请先创建 config.py 文件")
        return 1

    cred = await ensure_credential()
    client = BiliClient(cred)

    # 获取自己的 UID（而非 TARGET_UID）
    self_info = await client.get_self_info()
    uid = self_info["mid"]
    nickname = self_info.get("name", "")
    print(f"当前账号: {nickname} (UID: {uid})")

    kind = "转发" if forwards_only else "动态"
    checkpoint_path = Path(checkpoint_file) if checkpoint_file else CLEAN_CHECKPOINT_FILE
    pending = _load_clean_checkpoint(checkpoint_path, uid)

    if pending is not None:
        print(f"发现未完成的清理断点，剩余 {len(pending)} 条，继续清理...")
    else:
        print(f"正在扫描 {days} 天前的旧{kind}（一次性收集待删列表）...")
        try:
            pending = await fetch_own_dynamics(
                uid,
                client,
                days=days,
                page_delay=1.2,
                forwards_only=forwards_only,
            )
        except BiliStopTaskError:
            raise
        except Exception as e:
            print(f"获取旧{kind}失败: {sanitize_error(e)}")
            return 1
        if not pending:
            print(f"没有找到 {days} 天前的旧{kind}")
            return 0

    pending.sort(key=lambda x: x["timestamp"])
    batch_size = limit if limit and limit > 0 else 50
    preview_limit = min(len(pending), batch_size)

    print(f"\n待清理 {len(pending)} 条 {days} 天前的旧{kind}:")
    print(f"{'序号':<6}{'发布时间':<22}{'动态 ID':<20}{'内容摘要'}")
    print("-" * 80)
    for i, d in enumerate(pending[:preview_limit], 1):
        pub_time = datetime.fromtimestamp(d["timestamp"]).strftime("%Y-%m-%d %H:%M:%S")
        summary = d["content_summary"][:30] if d.get("content_summary") else "(无文字内容)"
        print(f"{i:<6}{pub_time:<22}{d['dynamic_id']:<20}{summary}")
    if preview_limit < len(pending):
        print(f"... 仅展示前 {preview_limit} 条，共 {len(pending)} 条")

    if not confirm:
        print(f"\n共 {len(pending)} 条旧{kind}将被删除，删除时会分批限速执行。")
        try:
            answer = input("确认删除？(y/N): ").strip().lower()
        except EOFError:
            print("\n未检测到交互输入，已取消删除；请使用 --confirm 直接执行。")
            return 1
        if answer != "y":
            print("已取消")
            return 0

    _save_clean_checkpoint(
        checkpoint_path, uid, days, forwards_only, pending
    )

    remaining = list(pending)
    total_success = 0
    total_fail = 0
    print(f"\n开始分批删除（每批最多 {batch_size} 条，共 {len(remaining)} 条）...")

    while remaining:
        batch = remaining[:batch_size]
        batch_success = 0
        failed = False
        print(f"\n--- 删除本批 {len(batch)} 条（剩余 {len(remaining)} 条） ---")

        for i, d in enumerate(batch, 1):
            dyn_id = d["dynamic_id"]
            print(f"[{i}/{len(batch)}] 删除动态 {dyn_id}...", end=" ")
            try:
                result = await delete_dynamic(dyn_id, cred)
            except BiliStopTaskError:
                if batch_success:
                    del remaining[:batch_success]
                _save_clean_checkpoint(
                    checkpoint_path, uid, days, forwards_only, remaining
                )
                print("中断")
                raise
            except Exception as e:
                print(f"失败: {sanitize_error(e)}")
                failed = True
                total_fail += 1
                break

            if not result:
                print("失败")
                failed = True
                total_fail += 1
                break

            print("成功")
            batch_success += 1
            total_success += 1
            await asyncio.sleep(random.uniform(0.3, 0.8))

        if batch_success:
            del remaining[:batch_success]

        if failed:
            _save_clean_checkpoint(
                checkpoint_path, uid, days, forwards_only, remaining
            )
            print(
                f"本批出现失败（可能触发风控），停止后续批次；"
                f"剩余 {len(remaining)} 条已保存断点。"
            )
            break

        _save_clean_checkpoint(
            checkpoint_path, uid, days, forwards_only, remaining
        )
        print(f"本批完成: 成功 {batch_success}, 失败 0")
        if remaining:
            print("等待后继续下一批...")
            await asyncio.sleep(random.uniform(3.0, 6.0))

    if total_fail:
        print(
            f"\n清理中断: 成功 {total_success}, 失败 {total_fail}, "
            f"剩余 {len(remaining)} 条"
        )
        return 1
    print(f"\n清理完成: 成功 {total_success}, 失败 {total_fail}")
    return 0
