"""
CLI 入口
"""

import asyncio
import json
import random
import sys
import time
from collections import OrderedDict

from bilibili_lottery.bili_client import BiliClient, BiliStopTaskError
from bilibili_lottery.clean import cmd_clean
from bilibili_lottery.follow import cmd_follow
from bilibili_lottery.sources import (
    LotteryCandidate,
    TargetAccountSource,
    _feed_item_id,
    get_dynamic_detail,
    get_dynamic_detail_with_timestamp,
)
from bilibili_lottery.participant import (
    participate_forward_lottery,
    participate_interactive_lottery,
    random_interact_hot,
)
from bilibili_lottery.notifier import (
    check_cookie_valid,
    check_lottery_winning,
    mark_notified_winnings,
    print_winning_notifications,
)
from bilibili_lottery.parser import (
    extract_dynamic_id,
    parse_forward_requirements,
)
from bilibili_lottery.behavior.service import (
    behavior_plan,
    behavior_preview,
    behavior_random,
    behavior_run_session,
    behavior_status,
    mark_session_missed,
)
from bilibili_lottery.behavior.settings import load_settings as load_behavior_settings
from bilibili_lottery.classifier import classify_dynamics
from bilibili_lottery.config_loader import load_config
from bilibili_lottery.discovery import (
    DEFAULT_DISCOVERY_KEYWORDS,
    discover_sources,
)
from bilibili_lottery.locking import AlreadyRunningError, run_lock
from bilibili_lottery.maintenance import cmd_maintenance
from bilibili_lottery.migrate import cmd_migrate
from bilibili_lottery.paths import CLASSIFIED_DIR, LATEST_FILE
from bilibili_lottery.redact import sanitize_error
from bilibili_lottery.status import cmd_status
from bilibili_lottery.state import (
    DISCOVERED_STATUS_CANDIDATE,
    DISCOVERED_STATUS_ENABLED,
    DISCOVERED_STATUS_IGNORED,
    StateStore,
)
from bilibili_lottery.utils import (
    COMMENT_PRESETS,
    atomic_write_json,
    clean_old_logs,
    ensure_credential,
    log_action,
    log_winning,
    serverchan_push,
)


def _get_state() -> StateStore:
    """加载状态库并自动导入旧版 JSON 状态"""
    store = StateStore()
    store.import_legacy()
    store.import_legacy_crawled_ids()
    return store


async def cmd_fetch(uid: int):
    """获取动态并分类"""
    try:
        user_config = load_config()
    except ModuleNotFoundError:
        print("请先创建 config.py 文件")
        return

    cred = await ensure_credential()
    client = BiliClient(cred)
    max_age = getattr(user_config, "MAX_DYNAMIC_AGE_HOURS", 168)

    print(f"正在获取 UID {uid} 的动态...")
    source = TargetAccountSource(uid, max_age_hours=max_age)
    fetched = await source.fetch(client, limit=20)
    dynamics = fetched.raw_dynamics

    if not dynamics:
        print("没有新的动态")
        return

    # 分类
    classified = classify_dynamics(dynamics)

    # 保存 latest.json
    atomic_write_json(LATEST_FILE, dynamics)

    # 保存分类文件
    for cat_name, items in classified.items():
        if items:
            file_path = CLASSIFIED_DIR / f"{cat_name}.json"
            atomic_write_json(file_path, items)

    print(f"获取完成，共发现:")
    for cat_name, items in classified.items():
        if items:
            print(f"  {cat_name}: {len(items)} 个")

    return classified


def _candidate_from_row(row: dict) -> LotteryCandidate:
    raw_uid = row.get("author_uid") or 0
    try:
        author_uid = int(raw_uid)
    except (TypeError, ValueError):
        author_uid = 0
    return LotteryCandidate(
        dyn_id=str(row.get("dyn_id") or ""),
        kind=str(row.get("kind") or "forward"),
        author_uid=author_uid,
        name=str(row.get("name") or ""),
        url=str(row.get("url") or ""),
        origin_dyn_id=str(row.get("origin_dyn_id") or ""),
    )


async def cmd_run():
    """执行完整工作流（支持多目标 UID）"""
    try:
        user_config = load_config()
    except ModuleNotFoundError:
        print("请先创建 config.py 文件")
        return

    # 清理旧日志
    clean_old_logs()

    cred = await ensure_credential()
    client = BiliClient(cred)

    max_age = int(getattr(user_config, "MAX_DYNAMIC_AGE_HOURS", 168))
    max_process = int(getattr(user_config, "MAX_DYNAMICS_TO_PROCESS", 100))
    flat_uids = set(getattr(user_config, "FLAT_FORWARD_UIDS", []))
    store = _get_state()
    store.expire_pending_candidates(max_age)

    # 构建 UID 列表：主目标 + 额外汇总号 + 已确认的自动发现来源
    uids = [user_config.TARGET_UID]
    extra = getattr(user_config, "TARGET_UIDS", [])
    uids.extend(extra)
    for discovered_uid, discovered_flat in store.enabled_discovered_sources():
        uids.append(discovered_uid)
        if discovered_flat:
            flat_uids.add(discovered_uid)
    uids = list(dict.fromkeys(uids))

    # ---- 阶段 1：获取各 UID 的新动态，候选写入队列后即可安全推进游标 ----
    all_dynamics = []
    for uid_idx, uid in enumerate(uids):
        print(f"\n正在获取 UID {uid} 的动态...")
        source = TargetAccountSource(
            uid,
            flat=uid in flat_uids,
            max_age_hours=max_age,
        )
        cursor_key = f"target:{uid}"
        previous_cursor = store.get_cursor(cursor_key)
        fetched = await source.fetch(
            client,
            limit=20,
            skip_ids=store.skip_ids(),
            cursor=previous_cursor,
            store=store,
        )
        if fetched.candidates:
            added = store.record_candidates(fetched.candidates, source_uid=uid)
            print(
                f"  UID {uid}: 解析到 {len(fetched.candidates)} 个候选抽奖，"
                f"新增待处理 {added} 条"
            )
        if fetched.raw_dynamics:
            print(f"  UID {uid}: 获取到 {len(fetched.raw_dynamics)} 条动态")
            all_dynamics.extend(fetched.raw_dynamics)
        else:
            print(f"  UID {uid}: 没有新的动态")

        source_ids = [_feed_item_id(item) for item in fetched.raw_dynamics]
        failed_source_ids = set(fetched.failed_source_ids or ())
        processable_ids = [
            dyn_id for dyn_id in source_ids
            if dyn_id and dyn_id not in failed_source_ids
        ]
        if source_ids:
            store.record_source_dynamics(uid, source_ids)
        if processable_ids:
            store.mark_source_dynamics_processed(processable_ids)
        if failed_source_ids:
            print(
                f"  UID {uid}: {len(failed_source_ids)} 条来源动态解析失败，"
                "游标暂不推进，下轮重试"
            )
        elif fetched.next_cursor and fetched.next_cursor != previous_cursor:
            store.set_cursor(cursor_key, fetched.next_cursor)

        # UID 间间隔，避免风控
        if uid_idx < len(uids) - 1:
            await asyncio.sleep(random.uniform(3, 6))

    # ---- 阶段 2：保存最新动态与分类文件 ----
    if all_dynamics:
        atomic_write_json(LATEST_FILE, all_dynamics)
        full_classified = classify_dynamics(all_dynamics)
        for cat_name in ("forward", "charge", "subscribe", "interact"):
            file_path = CLASSIFIED_DIR / f"{cat_name}.json"
            atomic_write_json(file_path, full_classified.get(cat_name, []))

    # ---- 阶段 3：从持久化候选队列取限量任务参与，未处理的下轮继续 ----
    pending_rows = store.pending_candidates(limit=max_process)
    if not pending_rows:
        print("没有待处理的抽奖候选，退出")
        log_action("run", "", uids[0], "skipped", "no_pending_candidates")
        return

    print(
        f"\n本轮待处理候选 {len(pending_rows)} 条"
        f"（单轮上限 {max_process}，剩余留待下轮）"
    )

    grouped: "OrderedDict[str, list[dict]]" = OrderedDict()
    for row in pending_rows:
        grouped.setdefault(str(row.get("source_uid") or ""), []).append(row)
    ordered_keys = [str(uid) for uid in uids if str(uid) in grouped]
    ordered_keys.extend(key for key in grouped if key not in set(ordered_keys))

    for group_idx, uid_key in enumerate(ordered_keys):
        rows = grouped[uid_key]
        if group_idx > 0:
            wait = random.uniform(15, 30)
            print(f"\n等待 {wait:.0f} 秒后处理下一个 UID...")
            await asyncio.sleep(wait)

        print(f"\n{'='*50}")
        print(f"  处理 UID {uid_key} 的抽奖")
        print(f"{'='*50}")

        candidates = [_candidate_from_row(row) for row in rows]
        forward_candidates = [
            c for c in candidates if c.kind == "forward"
        ]
        interact_candidates = [
            c for c in candidates if c.kind == "interact"
        ]
        unsupported_candidates = [
            c for c in candidates
            if c.kind not in ("forward", "interact")
        ]
        for candidate in unsupported_candidates:
            dyn_id = candidate.dyn_id
            reason = f"暂不支持的抽奖类型: {candidate.kind}"
            print(f"跳过候选 {dyn_id}: {reason}")
            if dyn_id:
                store.mark_skipped(
                    dyn_id,
                    reason=reason,
                    action=candidate.kind,
                    author_uid=candidate.author_uid,
                    url=candidate.url,
                )
                store.mark_candidates_processed([dyn_id])
        if uid_key in {str(uid) for uid in flat_uids}:
            print(f"平铺模式: 待处理抽奖链接 {len(forward_candidates)} 个")
        else:
            print(
                f"分类结果: 转发抽奖 {len(forward_candidates)} 个, "
                f"互动抽奖 {len(interact_candidates)} 个"
            )

        # 处理转发抽奖
        for candidate in forward_candidates:
            url = candidate.url
            dyn_id = candidate.dyn_id

            if not dyn_id:
                print(f"无法提取动态 ID: {url}")
                continue

            if not store.should_process(dyn_id):
                print(f"动态 {dyn_id} 已参与或已超过重试上限，跳过")
                store.mark_candidates_processed([dyn_id])
                continue

            print(f"\n=== 处理转发抽奖: {candidate.name[:30]}... ===")
            print(f"URL: {url}")
            print(f"动态 ID: {dyn_id}")

            author_uid = candidate.author_uid
            try:
                content, author_uid, pub_ts = (
                    await get_dynamic_detail_with_timestamp(dyn_id, client)
                )
                print(f"动态内容: {content[:50]}...")
                print(f"作者 UID: {author_uid}")

                if pub_ts and (time.time() - pub_ts) > max_age * 3600:
                    reason = "动态已超过最大时效"
                    print(f"跳过: {reason}")
                    store.mark_skipped(
                        dyn_id, reason=reason, action="forward",
                        author_uid=author_uid, url=url,
                    )
                    store.mark_candidates_processed([dyn_id])
                else:
                    try:
                        requirements = parse_forward_requirements(
                            content, require_match=True
                        )
                    except ValueError as e:
                        reason = sanitize_error(e)
                        print(f"跳过: {reason}")
                        log_action(
                            "process_forward", dyn_id, 0, "skipped", str(e)
                        )
                        store.mark_skipped(
                            dyn_id, reason=reason, action="forward",
                            author_uid=author_uid, url=url,
                        )
                        store.mark_candidates_processed([dyn_id])
                    else:
                        print(f"解析要求: {requirements}")
                        random_comment = random.choice(COMMENT_PRESETS)
                        result = await participate_forward_lottery(
                            dyn_id, author_uid, requirements, cred,
                            comment_content=random_comment,
                            completed_actions=store.get_completed_actions(dyn_id),
                            on_action_success=lambda action, dyn_id=dyn_id: store.mark_action_completed(dyn_id, action),
                        )
                        print(f"结果: {result}")
                        store.mark_participated(
                            dyn_id, action="forward",
                            author_uid=author_uid, url=url,
                        )
                        store.mark_candidates_processed([dyn_id])
                        print(f"已记录为已参与: {dyn_id}")

            except BiliStopTaskError:
                raise
            except Exception as e:
                print(f"处理失败: {sanitize_error(e)}")
                log_action("process_forward", dyn_id, 0, "failed", str(e))
                store.mark_failed(
                    dyn_id, str(e), action="forward",
                    author_uid=author_uid, url=url,
                )
                if not store.should_process(dyn_id):
                    store.mark_candidates_processed([dyn_id])
                print(f"已记录失败（可重试）: {dyn_id}")

            # 间隔
            await asyncio.sleep(random.uniform(5, 10))

        # 处理互动抽奖
        for candidate in interact_candidates:
            url = candidate.url
            dyn_id = candidate.dyn_id

            if not dyn_id:
                print(f"无法提取动态 ID: {url}")
                continue

            if not store.should_process(dyn_id):
                print(f"动态 {dyn_id} 已参与或已超过重试上限，跳过")
                store.mark_candidates_processed([dyn_id])
                continue

            print(f"\n=== 处理互动抽奖: {candidate.name[:30]}... ===")
            print(f"URL: {url}")
            print(f"动态 ID: {dyn_id}")

            author_uid = candidate.author_uid
            try:
                content, author_uid, pub_ts = (
                    await get_dynamic_detail_with_timestamp(dyn_id, client)
                )
                print(f"作者 UID: {author_uid}")

                if pub_ts and (time.time() - pub_ts) > max_age * 3600:
                    reason = "动态已超过最大时效"
                    print(f"跳过: {reason}")
                    store.mark_skipped(
                        dyn_id, reason=reason, action="interact",
                        author_uid=author_uid, url=url,
                    )
                    store.mark_candidates_processed([dyn_id])
                else:
                    parsed = parse_forward_requirements(
                        content, require_match=False
                    )
                    requirements = {
                        "follow": True,
                        "repost": True,
                        "comment": bool(parsed.get("comment")),
                        "like": bool(parsed.get("like")),
                    }
                    result = await participate_interactive_lottery(
                        dyn_id, author_uid, cred,
                        completed_actions=store.get_completed_actions(dyn_id),
                        on_action_success=lambda action, dyn_id=dyn_id: store.mark_action_completed(dyn_id, action),
                        requirements=requirements,
                    )
                    print(f"结果: {result}")
                    store.mark_participated(
                        dyn_id, action="interact",
                        author_uid=author_uid, url=url,
                    )
                    store.mark_candidates_processed([dyn_id])
                    print(f"已记录为已参与: {dyn_id}")

            except BiliStopTaskError:
                raise
            except Exception as e:
                print(f"处理失败: {sanitize_error(e)}")
                log_action("process_interact", dyn_id, 0, "failed", str(e))
                store.mark_failed(
                    dyn_id, str(e), action="interact",
                    author_uid=author_uid, url=url,
                )
                if not store.should_process(dyn_id):
                    store.mark_candidates_processed([dyn_id])
                print(f"已记录失败（可重试）: {dyn_id}")

        # 间隔
        await asyncio.sleep(random.uniform(5, 10))

    print("\n工作流执行完成")


async def cmd_forward():
    """处理转发抽奖（独立运行）"""
    try:
        user_config = load_config()
    except ModuleNotFoundError:
        print("请先创建 config.py 文件")
        return

    cred = await ensure_credential()
    client = BiliClient(cred)
    uid = user_config.TARGET_UID

    forward_file = CLASSIFIED_DIR / "forward.json"
    if not forward_file.exists():
        print("请先运行: python fetch.py run")
        return

    with open(forward_file, "r", encoding="utf-8") as f:
        forward_items = json.load(f)

    print(f"找到 {len(forward_items)} 个转发抽奖")

    store = _get_state()

    for i, item in enumerate(forward_items, 1):
        url = item.get("url", "")
        dyn_id = extract_dynamic_id(url) or item.get("dyn_id", "")

        if not dyn_id or not store.should_process(dyn_id):
            continue

        print(f"\n=== [转发抽奖] 处理 {i}/{len(forward_items)}: {item['name'][:30]}... ===")

        author_uid = item.get("author_uid", "")
        try:
            content, author_uid = await get_dynamic_detail(dyn_id, client)
            requirements = parse_forward_requirements(
                content, require_match=True
            )

            random_comment = random.choice(COMMENT_PRESETS)
            result = await participate_forward_lottery(
                dyn_id, author_uid, requirements, cred,
                comment_content=random_comment,
                completed_actions=store.get_completed_actions(dyn_id),
                on_action_success=lambda action, dyn_id=dyn_id: store.mark_action_completed(dyn_id, action),
            )
            print(f"结果: {result}")

            store.mark_participated(
                dyn_id, action="forward", author_uid=author_uid, url=url
            )

        except BiliStopTaskError:
            raise
        except Exception as e:
            print(f"失败: {sanitize_error(e)}")
            store.mark_failed(
                dyn_id, str(e), action="forward",
                author_uid=author_uid, url=url
            )

        await asyncio.sleep(random.uniform(5, 10))


async def cmd_interact():
    """处理互动抽奖（独立运行）"""
    try:
        user_config = load_config()
    except ModuleNotFoundError:
        print("请先创建 config.py 文件")
        return

    cred = await ensure_credential()
    client = BiliClient(cred)
    uid = user_config.TARGET_UID

    interact_file = CLASSIFIED_DIR / "interact.json"
    if not interact_file.exists():
        print("请先运行: python fetch.py run")
        return

    with open(interact_file, "r", encoding="utf-8") as f:
        interact_items = json.load(f)

    print(f"找到 {len(interact_items)} 个互动抽奖")

    store = _get_state()

    for i, item in enumerate(interact_items, 1):
        url = item.get("url", "")
        dyn_id = extract_dynamic_id(url) or item.get("dyn_id", "")

        if not dyn_id or not store.should_process(dyn_id):
            continue

        print(f"\n=== [互动抽奖] 处理 {i}/{len(interact_items)}: {item['name'][:30]}... ===")

        author_uid = item.get("author_uid", "")
        try:
            content, author_uid = await get_dynamic_detail(dyn_id, client)
            print(f"作者 UID: {author_uid}")
            parsed = parse_forward_requirements(content, require_match=False)
            requirements = {
                "follow": True,
                "repost": True,
                "comment": bool(parsed.get("comment")),
                "like": bool(parsed.get("like")),
            }

            result = await participate_interactive_lottery(
                dyn_id, author_uid, cred,
                completed_actions=store.get_completed_actions(dyn_id),
                on_action_success=lambda action, dyn_id=dyn_id: store.mark_action_completed(dyn_id, action),
                requirements=requirements,
            )
            print(f"结果: {result}")

            store.mark_participated(
                dyn_id, action="interact", author_uid=author_uid, url=url
            )

        except BiliStopTaskError:
            raise
        except Exception as e:
            print(f"失败: {sanitize_error(e)}")
            store.mark_failed(
                dyn_id, str(e), action="interact",
                author_uid=author_uid, url=url
            )

        await asyncio.sleep(random.uniform(5, 10))


async def cmd_check_lottery():
    """检测可能的中奖通知"""
    try:
        user_config = load_config()
    except ModuleNotFoundError:
        print("请先创建 config.py 文件")
        return

    cred = await ensure_credential()
    sckey = getattr(user_config, 'SERVERCHAN_SCKEY', '') or ''

    print("正在检测通知中可能的中奖信息...")
    results = await check_lottery_winning(cred)

    # 打印结果
    print_winning_notifications(results)

    # 记录到日志并推送
    for notification in results:
        log_winning(notification)

    # Server酱推送
    if results and sckey:
        title = f"检测到 {len(results)} 条可能的中奖通知"
        content_lines = [f"检测到 {len(results)} 条可能的中奖通知:\n"]
        for i, item in enumerate(results, 1):
            content_lines.append(f"{i}. 来源: {item['source']}")
            content_lines.append(f"   内容: {item['content'][:50]}...")
            content_lines.append(f"   链接: {item['url']}")
            content_lines.append(f"   时间: {item['time']}")
            content_lines.append("")

        content = "\n".join(content_lines)
        print(f"\n正在推送 Server酱...")
        success = serverchan_push(sckey, title, content)
        if success:
            mark_notified_winnings(results)
            print("推送成功!")
        else:
            print("推送失败，请检查 SCKEY")
    elif results:
        mark_notified_winnings(results)


async def cmd_check_cookie():
    """检查 Cookie 是否有效，失效时推送通知"""
    try:
        user_config = load_config()
    except ModuleNotFoundError:
        print("请先创建 config.py 文件")
        return

    cred = await ensure_credential()
    sckey = getattr(user_config, 'SERVERCHAN_SCKEY', '') or ''

    print("正在检查 Cookie 有效性...")
    is_valid = await check_cookie_valid(cred)

    if is_valid:
        print("Cookie 有效")
        return

    print("Cookie 已失效!")

    # Server酱推送
    if sckey:
        title = "B站 Cookie 已失效"
        content = "请运行 python login_qrcode.py 重新扫码登录"

        print("正在推送 Server酱...")
        success = serverchan_push(sckey, title, content)
        if success:
            print("推送成功!")
        else:
            print("推送失败，请检查 SCKEY")
    else:
        print("未配置 SERVERCHAN_SCKEY，跳过推送")


async def cmd_random_interact(count: int | None = None):
    """兼容入口：立即执行一次受每日配额约束的行为会话"""
    settings = load_behavior_settings()
    return await behavior_random(settings, count)


def _behavior_args() -> list[str]:
    return sys.argv[2:]


def cmd_behavior() -> int:
    """处理 behavior 子命令"""
    args = _behavior_args()
    if not args:
        print(
            "用法: python fetch.py behavior "
            "[plan [--date YYYY-MM-DD]|preview|status|run-session --session-id ID]"
        )
        return 1
    settings = load_behavior_settings()
    subcommand = args[0]
    if subcommand == "plan":
        target_date = None
        if "--date" in args:
            index = args.index("--date")
            if index + 1 < len(args):
                target_date = args[index + 1]
        return behavior_plan(settings, target_date)
    if subcommand == "preview":
        return asyncio.run(behavior_preview(settings))
    if subcommand == "status":
        return behavior_status(settings)
    if subcommand == "run-session":
        session_id = None
        if "--session-id" in args:
            index = args.index("--session-id")
            if index + 1 < len(args):
                try:
                    session_id = int(args[index + 1])
                except ValueError:
                    session_id = None
        if session_id is None:
            print("请提供有效的 --session-id")
            return 1
        return asyncio.run(behavior_run_session(settings, session_id))
    print(f"未知 behavior 子命令: {subcommand}")
    return 1


def _behavior_session_id_from_argv(argv) -> int | None:
    if len(argv) < 5 or argv[1] != "behavior" or argv[2] != "run-session":
        return None
    if "--session-id" not in argv:
        return None
    index = argv.index("--session-id")
    if index + 1 >= len(argv):
        return None
    try:
        return int(argv[index + 1])
    except ValueError:
        return None


def _print_discovered_sources(store: StateStore, status: str | None = None):
    rows = store.list_discovered_sources(status=status)
    if not rows:
        print("没有符合条件的候选来源")
        return

    print(f"{'UID':<20} {'昵称':<18} {'来源':<18} {'命中':<6} {'模式':<6} {'状态':<10} 示例")
    print("-" * 110)
    for row in rows:
        mode = "平铺" if row["flat"] else "分类"
        name = (row["name"] or "")[:16]
        source = (row["source"] or "")[:16]
        print(
            f"{row['uid']:<20} {name:<18} {source:<18} "
            f"{row['hit_count']:<6} {mode:<6} {row['status']:<10} "
            f"{row['sample_url']}"
        )


async def cmd_discover():
    """扫描关注流和用户搜索结果，自动发现潜在抽奖聚合账号"""
    try:
        user_config = load_config()
    except ModuleNotFoundError:
        print("请先创建 config.py 文件")
        return

    cred = await ensure_credential()
    client = BiliClient(cred)
    store = _get_state()

    exclude_uids = set()
    target_uid = getattr(user_config, "TARGET_UID", None)
    if target_uid:
        exclude_uids.add(target_uid)
    exclude_uids.update(getattr(user_config, "TARGET_UIDS", []) or [])
    exclude_uids.update(getattr(user_config, "EXCLUDE_UIDS", []) or [])
    try:
        self_info = await client.get_self_info()
        self_uid = self_info.get("mid") if isinstance(self_info, dict) else None
        if self_uid:
            exclude_uids.add(self_uid)
    except BiliStopTaskError:
        raise
    except Exception as e:
        print(f"获取当前账号信息失败，继续发现: {sanitize_error(e)}")

    keywords = getattr(
        user_config,
        "DISCOVERY_KEYWORDS",
        list(DEFAULT_DISCOVERY_KEYWORDS),
    )
    if isinstance(keywords, str):
        keywords = [keywords]
    follow_limit = int(getattr(user_config, "DISCOVERY_FOLLOW_LIMIT", 200))
    min_links = int(getattr(user_config, "DISCOVERY_MIN_LINKS", 2))
    search_pages = int(getattr(user_config, "DISCOVERY_SEARCH_PAGES", 1))

    print("正在自动发现潜在聚合账号...")
    summary = await discover_sources(
        client,
        store,
        follow_limit=follow_limit,
        keywords=keywords,
        search_pages=search_pages,
        exclude_uids=exclude_uids,
        min_links=min_links,
    )

    print(
        f"扫描关注流 {summary.scanned_follow} 条，候选命中 "
        f"{summary.follow_hits} 条；搜索用户 {summary.scanned_search} 个，"
        f"候选命中 {summary.search_hits} 个；新增记录 {summary.new_records} 条"
    )
    print("\n当前候选来源:")
    _print_discovered_sources(store, DISCOVERED_STATUS_CANDIDATE)


def cmd_list_sources():
    store = _get_state()
    _print_discovered_sources(store)


def cmd_update_source(action: str, uid: str, flat: bool = False):
    status_map = {
        "enable": DISCOVERED_STATUS_ENABLED,
        "ignore": DISCOVERED_STATUS_IGNORED,
        "reset": DISCOVERED_STATUS_CANDIDATE,
    }
    status = status_map.get(action)
    if not status:
        print(f"未知操作: {action}")
        return

    store = _get_state()
    flat_value = True if flat else None
    if not store.set_discovered_source_status(uid, status, flat=flat_value):
        print(f"未找到候选来源 UID: {uid}")
        return
    print(f"已将 UID {uid} 设置为 {status}")


def main():
    if len(sys.argv) < 2:
        print("用法:")
        print("  python fetch.py run              - 执行完整工作流")
        print("  python fetch.py fetch <uid>      - 仅获取动态")
        print("  python fetch.py forward          - 处理转发抽奖")
        print("  python fetch.py interact         - 处理互动抽奖")
        print("  python fetch.py check-lottery    - 检测是否中奖")
        print("  python fetch.py check-cookie     - 检查 Cookie 是否有效")
        print("  python fetch.py status           - 查看配置、凭证、状态、任务记录与下次计划")
        print("  python fetch.py migrate [--confirm] - 迁移旧版 JSON 状态到 state.db")
        print("  python fetch.py maintenance      - 清理旧日志、行为库明细并压缩数据库")
        print("  python fetch.py follow          - 参与关注动态流中的抽奖")
        print("  python fetch.py random [N]       - 立即执行一次行为会话（可选浏览上限 N）")
        print("  python fetch.py behavior plan [--date YYYY-MM-DD] - 生成或查看行为计划")
        print("  python fetch.py behavior preview - 预览下一次行为会话（不写数据）")
        print("  python fetch.py behavior status  - 查看行为计划、配额与熔断状态")
        print("  python fetch.py behavior run-session --session-id ID - 执行指定行为会话")
        print("  python fetch.py clean [--days N] [--limit N] [--all] [--confirm] - 分批清理 N 天前的旧转发（默认 90 天、每批 50 条，确认后清完）")
        print("  python fetch.py discover         - 自动发现潜在聚合账号")
        print("  python fetch.py sources          - 查看候选来源")
        print("  python fetch.py sources enable <uid> [--flat] - 启用候选来源")
        print("  python fetch.py sources ignore <uid>          - 忽略候选来源")
        print("  python fetch.py sources reset <uid>           - 恢复为候选")
        print("  python login_qrcode.py            - 扫码登录（替代手动复制 cookie）")
        return

    mode = sys.argv[1]
    if mode == "status":
        return cmd_status() or 0
    try:
        with run_lock():
            return _dispatch(mode) or 0
    except AlreadyRunningError as e:
        print(str(e))
        session_id = _behavior_session_id_from_argv(sys.argv)
        if session_id is not None:
            try:
                mark_session_missed(session_id, "run_lock")
            except Exception as mark_exc:
                print(f"标记会话 missed 失败: {sanitize_error(mark_exc)}")
        return 1
    except BiliStopTaskError as e:
        print(f"任务已停止: {sanitize_error(e)}")
        return 1


def _dispatch(mode: str):
    if mode == "run":
        asyncio.run(cmd_run())
    elif mode == "fetch":
        if len(sys.argv) < 3:
            print("请提供 UID: python fetch.py fetch <uid>")
            return
        uid = int(sys.argv[2])
        asyncio.run(cmd_fetch(uid))
    elif mode == "forward":
        asyncio.run(cmd_forward())
    elif mode == "interact":
        asyncio.run(cmd_interact())
    elif mode == "check-lottery":
        asyncio.run(cmd_check_lottery())
    elif mode == "check-cookie":
        asyncio.run(cmd_check_cookie())
    elif mode == "status":
        return cmd_status()
    elif mode == "migrate":
        return cmd_migrate(confirm="--confirm" in sys.argv[2:])
    elif mode == "maintenance":
        return cmd_maintenance()
    elif mode == "follow":
        asyncio.run(cmd_follow())
    elif mode == "random":
        count = int(sys.argv[2]) if len(sys.argv) > 2 else None
        return asyncio.run(cmd_random_interact(count)) or 0
    elif mode == "behavior":
        return cmd_behavior()
    elif mode == "discover":
        asyncio.run(cmd_discover())
    elif mode == "sources":
        args = sys.argv[2:]
        if not args:
            cmd_list_sources()
        elif args[0] in ("enable", "ignore", "reset") and len(args) >= 2:
            flat_flag = "--flat" in args[2:]
            cmd_update_source(args[0], args[1], flat=flat_flag)
        else:
            print("用法: python fetch.py sources [enable|ignore|reset <uid> [--flat]]")
    elif mode == "clean":
        days = 90
        confirm = False
        forwards_only = True
        limit = 50
        args = sys.argv[2:]
        i = 0
        while i < len(args):
            if args[i] == "--days" and i + 1 < len(args):
                days = int(args[i + 1])
                i += 2
            elif args[i] == "--limit" and i + 1 < len(args):
                limit = int(args[i + 1])
                i += 2
            elif args[i] == "--all":
                forwards_only = False
                i += 1
            elif args[i] == "--confirm":
                confirm = True
                i += 1
            else:
                i += 1
        return asyncio.run(cmd_clean(
            days=days,
            confirm=confirm,
            forwards_only=forwards_only,
            limit=limit,
        ))
    else:
        print(f"未知模式: {mode}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())