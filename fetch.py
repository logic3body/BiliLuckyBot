"""
CLI 入口
"""

import asyncio
import importlib
import json
import random
import sys

from bilibili_lottery.bili_client import BiliClient
from bilibili_lottery.sources import (
    fetch_follow_lotteries,
    fetch_own_dynamics,
    fetch_up_dynamics,
    get_dynamic_author_uid,
    get_dynamic_content,
)
from bilibili_lottery.participant import (
    delete_dynamic,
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
    extract_opus_links,
    parse_forward_requirements,
)
from bilibili_lottery.classifier import classify_dynamics
from bilibili_lottery.paths import CLASSIFIED_DIR, LATEST_FILE
from bilibili_lottery.state import StateStore
from bilibili_lottery.utils import (
    COMMENT_PRESETS,
    clean_old_logs,
    ensure_credential,
    log_action,
    log_winning,
    serverchan_push,
)


def _get_state() -> StateStore:
    """加载状态库并导入旧版 participated.json"""
    store = StateStore()
    store.import_legacy()
    return store


async def cmd_fetch(uid: int):
    """获取动态并分类"""
    try:
        user_config = importlib.import_module("config")
    except ModuleNotFoundError:
        print("请先创建 config.py 文件")
        return

    cred = await ensure_credential()
    client = BiliClient(cred)
    max_age = getattr(user_config, "MAX_DYNAMIC_AGE_HOURS", 168)

    print(f"正在获取 UID {uid} 的动态...")
    dynamics = await fetch_up_dynamics(uid, client, limit=20, max_age_hours=max_age)

    if not dynamics:
        print("没有新的动态")
        return

    # 分类
    classified = classify_dynamics(dynamics)

    # 保存 latest.json
    with open(LATEST_FILE, "w", encoding="utf-8") as f:
        json.dump(dynamics, f, ensure_ascii=False, indent=2)

    # 保存分类文件
    for cat_name, items in classified.items():
        if items:
            file_path = CLASSIFIED_DIR / f"{cat_name}.json"
            with open(file_path, "w", encoding="utf-8") as f:
                json.dump(items, f, ensure_ascii=False, indent=2)

    print(f"获取完成，共发现:")
    for cat_name, items in classified.items():
        if items:
            print(f"  {cat_name}: {len(items)} 个")

    return classified


async def cmd_run():
    """执行完整工作流（支持多目标 UID）"""
    try:
        user_config = importlib.import_module("config")
    except ModuleNotFoundError:
        print("请先创建 config.py 文件")
        return

    # 清理旧日志
    clean_old_logs()

    cred = await ensure_credential()
    client = BiliClient(cred)

    # 构建 UID 列表：主目标 + 额外汇总号
    uids = [user_config.TARGET_UID]
    extra = getattr(user_config, "TARGET_UIDS", [])
    uids.extend(extra)

    max_age = getattr(user_config, "MAX_DYNAMIC_AGE_HOURS", 168)
    max_process = getattr(user_config, "MAX_DYNAMICS_TO_PROCESS", 2)
    store = _get_state()

    # ---- 阶段 1：获取所有 UID 的动态 ----
    uid_dynamics_list = []
    for uid in uids:
        print(f"\n正在获取 UID {uid} 的动态...")
        dynamics = await fetch_up_dynamics(uid, client, limit=20,
                                           max_age_hours=max_age,
                                           skip_ids=store.skip_ids())
        if not dynamics:
            print(f"  UID {uid}: 没有新的动态")
        else:
            print(f"  UID {uid}: 获取到 {len(dynamics)} 条动态")
            uid_dynamics_list.append((uid, dynamics))

        # UID 间间隔，避免风控
        if len(uid_dynamics_list) < len(uids):
            await asyncio.sleep(random.uniform(3, 6))

    if not uid_dynamics_list:
        print("所有 UID 都没有新的动态，退出")
        log_action("run", "", uids[0], "skipped", "no_new_dynamics")
        return

    # ---- 阶段 2：合并动态、保存分类文件 ----
    all_dynamics = []
    for _, dynamics in uid_dynamics_list:
        all_dynamics.extend(dynamics)

    # 保存 latest.json
    with open(LATEST_FILE, "w", encoding="utf-8") as f:
        json.dump(all_dynamics, f, ensure_ascii=False, indent=2)

    # 全量分类（供 cmd_forward / cmd_interact 使用）
    full_classified = classify_dynamics(all_dynamics)
    for cat_name, items in full_classified.items():
        if items:
            file_path = CLASSIFIED_DIR / f"{cat_name.replace('抽奖', '')}.json"
            with open(file_path, "w", encoding="utf-8") as f:
                json.dump(items, f, ensure_ascii=False, indent=2)

    # ---- 阶段 3：逐 UID 参与抽奖 ----
    for uid_idx, (uid, dynamics) in enumerate(uid_dynamics_list):
        # UID 间间隔（最后一个不需要）
        if uid_idx > 0:
            wait = random.uniform(15, 30)
            print(f"\n等待 {wait:.0f} 秒后处理下一个 UID...")
            await asyncio.sleep(wait)

        print(f"\n{'='*50}")
        print(f"  处理 UID {uid} 的抽奖")
        print(f"{'='*50}")

        # 读取 flat UID 列表
        flat_uids = getattr(user_config, "FLAT_FORWARD_UIDS", [])

        # 只取最新 N 条动态参与抽奖
        dynamics_to_process = dynamics[:max_process]

        if uid in flat_uids:
            # "平铺转发"模式：直接从内容提取链接，全部当转发抽奖处理
            classified = {"forward": [], "charge": [], "subscribe": [], "interact": []}
            for opus_info in dynamics_to_process:
                items = extract_opus_links(opus_info)
                classified["forward"].extend(items)
            print(f"平铺模式: 提取到 {len(classified['forward'])} 个抽奖链接")
        else:
            classified = classify_dynamics(dynamics_to_process)
            print(f"分类结果: 转发抽奖 {len(classified['forward'])} 个, 互动抽奖 {len(classified['interact'])} 个")

        print(f"（仅处理最新 {len(dynamics_to_process)} 条动态中的抽奖）")

        # 处理转发抽奖
        for item in classified["forward"]:
            url = item.get("url", "")
            dyn_id = extract_dynamic_id(url)

            if not dyn_id:
                print(f"无法提取动态 ID: {url}")
                continue

            if not store.should_process(dyn_id):
                print(f"动态 {dyn_id} 已参与或已超过重试上限，跳过")
                continue

            print(f"\n=== 处理转发抽奖: {item['name'][:30]}... ===")
            print(f"URL: {url}")
            print(f"动态 ID: {dyn_id}")

            author_uid = item.get("author_uid", "")
            try:
                # 获取动态内容和作者 UID
                content = await get_dynamic_content(dyn_id, client)
                author_uid = await get_dynamic_author_uid(dyn_id, client)
                print(f"动态内容: {content[:50]}...")
                print(f"作者 UID: {author_uid}")

                requirements = parse_forward_requirements(content)
                print(f"解析要求: {requirements}")

                random_comment = random.choice(COMMENT_PRESETS)
                result = await participate_forward_lottery(
                    dyn_id, author_uid, requirements, cred,
                    comment_content=random_comment
                )
                print(f"结果: {result}")

                store.mark_participated(
                    dyn_id, action="forward", author_uid=author_uid, url=url
                )
                print(f"已记录为已参与: {dyn_id}")

            except Exception as e:
                print(f"处理失败: {e}")
                log_action("process_forward", dyn_id, 0, "failed", str(e))
                store.mark_failed(
                    dyn_id, str(e), action="forward",
                    author_uid=author_uid, url=url
                )
                print(f"已记录失败（可重试）: {dyn_id}")

            # 间隔
            await asyncio.sleep(random.uniform(5, 10))

        # 处理互动抽奖
        for item in classified["interact"]:
            url = item.get("url", "")
            dyn_id = extract_dynamic_id(url)

            if not dyn_id:
                print(f"无法提取动态 ID: {url}")
                continue

            if not store.should_process(dyn_id):
                print(f"动态 {dyn_id} 已参与或已超过重试上限，跳过")
                continue

            print(f"\n=== 处理互动抽奖: {item['name'][:30]}... ===")
            print(f"URL: {url}")
            print(f"动态 ID: {dyn_id}")

            author_uid = item.get("author_uid", "")
            try:
                # 获取作者 UID
                author_uid = await get_dynamic_author_uid(dyn_id, client)
                print(f"作者 UID: {author_uid}")

                result = await participate_interactive_lottery(dyn_id, author_uid, cred)
                print(f"结果: {result}")

                store.mark_participated(
                    dyn_id, action="interact", author_uid=author_uid, url=url
                )
                print(f"已记录为已参与: {dyn_id}")

            except Exception as e:
                print(f"处理失败: {e}")
                log_action("process_interact", dyn_id, 0, "failed", str(e))
                store.mark_failed(
                    dyn_id, str(e), action="interact",
                    author_uid=author_uid, url=url
                )
                print(f"已记录失败（可重试）: {dyn_id}")

            # 间隔
            await asyncio.sleep(random.uniform(5, 10))

    print("\n工作流执行完成")


async def cmd_forward():
    """处理转发抽奖（独立运行）"""
    try:
        user_config = importlib.import_module("config")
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
            content = await get_dynamic_content(dyn_id, client)
            author_uid = await get_dynamic_author_uid(dyn_id, client)
            requirements = parse_forward_requirements(content)

            random_comment = random.choice(COMMENT_PRESETS)
            result = await participate_forward_lottery(
                dyn_id, author_uid, requirements, cred,
                comment_content=random_comment
            )
            print(f"结果: {result}")

            store.mark_participated(
                dyn_id, action="forward", author_uid=author_uid, url=url
            )

        except Exception as e:
            print(f"失败: {e}")
            store.mark_failed(
                dyn_id, str(e), action="forward",
                author_uid=author_uid, url=url
            )

        await asyncio.sleep(random.uniform(5, 10))


async def cmd_interact():
    """处理互动抽奖（独立运行）"""
    try:
        user_config = importlib.import_module("config")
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
            author_uid = await get_dynamic_author_uid(dyn_id, client)
            print(f"作者 UID: {author_uid}")

            result = await participate_interactive_lottery(dyn_id, author_uid, cred)
            print(f"结果: {result}")

            store.mark_participated(
                dyn_id, action="interact", author_uid=author_uid, url=url
            )

        except Exception as e:
            print(f"失败: {e}")
            store.mark_failed(
                dyn_id, str(e), action="interact",
                author_uid=author_uid, url=url
            )

        await asyncio.sleep(random.uniform(5, 10))


async def cmd_check_lottery():
    """检测可能的中奖通知"""
    try:
        user_config = importlib.import_module("config")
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
        user_config = importlib.import_module("config")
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


async def cmd_random_interact(count: int = 3):
    """随机互动热门动态（模拟正常用户行为）"""
    try:
        user_config = importlib.import_module("config")
    except ModuleNotFoundError:
        print("请先创建 config.py 文件")
        return

    cred = await ensure_credential()
    client = BiliClient(cred)

    print(f"正在获取热门动态...")
    hot_items = await client.get_hot_dynamics()

    if not hot_items:
        print("未获取到热门动态")
        return

    # 随机选择指定数量的动态
    selected = random.sample(hot_items, min(count, len(hot_items)))
    print(f"将随机转发 {len(selected)} 条热门动态\n")

    for i, item in enumerate(selected, 1):
        # 提取动态 ID
        dyn_id = item.get("id_str", "") or item.get("id", "")
        if not dyn_id:
            continue

        # 提取作者信息
        modules = item.get("modules", {})
        author = modules.get("module_author", {})
        author_name = author.get("name", "未知")

        print(f"[{i}/{len(selected)}] 动态 {dyn_id} (作者: {author_name})")

        try:
            result = await random_interact_hot(dyn_id, cred)
            print(f"  结果: {result}")
        except Exception as e:
            print(f"  失败: {e}")

        # 随机间隔，模拟真人
        await asyncio.sleep(random.uniform(10, 30))

    print(f"\n随机转发完成")


async def cmd_follow():
    """处理关注动态流中的抽奖"""
    try:
        user_config = importlib.import_module("config")
    except ModuleNotFoundError:
        print("请先创建 config.py 文件")
        return

    cred = await ensure_credential()
    client = BiliClient(cred)

    # 获取自己的 UID
    self_info = await client.get_self_info()
    self_uid = self_info["mid"]

    # 排除自己、抽奖汇总号、以及配置中额外的 UID
    exclude_uids = {self_uid, user_config.TARGET_UID}
    extra = getattr(user_config, "EXCLUDE_UIDS", [])
    exclude_uids.update(extra)

    # 扫描条数配置
    scan_limit = getattr(user_config, "FOLLOW_SCAN_LIMIT", 500)

    store = _get_state()

    print("正在扫描关注动态流...")
    candidates = await fetch_follow_lotteries(
        client, limit=scan_limit, skip_ids=store.skip_ids(),
        exclude_uids=exclude_uids,
    )

    if not candidates:
        print("没有找到抽奖动态")
        return

    print(f"将参与 {len(candidates)} 条抽奖动态\n")

    for i, c in enumerate(candidates, 1):
        dyn_id = c["dyn_id"]
        if not store.should_process(dyn_id):
            continue

        print(f"[{i}/{len(candidates)}] {c['author_name']}: ", end="")
        print(f"{c['content'][:80]}...")

        try:
            requirements = parse_forward_requirements(c["content"])
            print(f"  解析要求: {requirements}")

            random_comment = random.choice(COMMENT_PRESETS)
            result = await participate_forward_lottery(
                dyn_id, c["author_uid"], requirements, cred,
                comment_content=random_comment
            )
            print(f"  结果: {result}")

            store.mark_participated(
                dyn_id, action="follow", author_uid=c["author_uid"]
            )

        except Exception as e:
            print(f"  处理失败: {e}")
            log_action("process_follow", dyn_id, c["author_uid"], "failed", str(e))
            store.mark_failed(
                dyn_id, str(e), action="follow", author_uid=c["author_uid"]
            )

        await asyncio.sleep(random.uniform(5, 10))

    print(f"\n关注动态流处理完成")


async def cmd_clean(days: int = 30, confirm: bool = False):
    """批量清理旧动态"""
    from datetime import datetime

    try:
        user_config = importlib.import_module("config")
    except ModuleNotFoundError:
        print("请先创建 config.py 文件")
        return

    cred = await ensure_credential()
    client = BiliClient(cred)

    # 获取自己的 UID（而非 TARGET_UID）
    self_info = await client.get_self_info()
    uid = self_info["mid"]
    nickname = self_info.get("name", "")
    print(f"当前账号: {nickname} (UID: {uid})")

    print(f"正在获取 {days} 天前的旧动态...")
    old_dynamics = await fetch_own_dynamics(uid, client, days=days)

    if not old_dynamics:
        print(f"没有找到 {days} 天前的动态")
        return

    # 按时间排序（旧的在前）
    old_dynamics.sort(key=lambda x: x["timestamp"])

    print(f"\n找到 {len(old_dynamics)} 条 {days} 天前的动态:\n")
    print(f"{'序号':<6}{'发布时间':<22}{'动态 ID':<20}{'内容摘要'}")
    print("-" * 80)
    for i, d in enumerate(old_dynamics, 1):
        pub_time = datetime.fromtimestamp(d["timestamp"]).strftime("%Y-%m-%d %H:%M:%S")
        summary = d["content_summary"][:30] if d["content_summary"] else "(无文字内容)"
        print(f"{i:<6}{pub_time:<22}{d['dynamic_id']:<20}{summary}")

    # 确认删除
    if not confirm:
        print(f"\n共 {len(old_dynamics)} 条动态将被删除。")
        answer = input("确认删除？(y/N): ").strip().lower()
        if answer != "y":
            print("已取消")
            return

    # 执行删除
    print(f"\n开始删除...")
    success_count = 0
    fail_count = 0

    for i, d in enumerate(old_dynamics, 1):
        dyn_id = d["dynamic_id"]
        print(f"[{i}/{len(old_dynamics)}] 删除动态 {dyn_id}...", end=" ")
        try:
            result = await delete_dynamic(dyn_id, cred)
            if result:
                print("成功")
                success_count += 1
            else:
                print("失败")
                fail_count += 1
        except Exception as e:
            print(f"失败: {e}")
            fail_count += 1

        # 随机延迟，避免触发风控
        await asyncio.sleep(random.uniform(0.3, 0.8))

    print(f"\n清理完成: 成功 {success_count}, 失败 {fail_count}, 共 {len(old_dynamics)} 条")


def main():
    if len(sys.argv) < 2:
        print("用法:")
        print("  python fetch.py run              - 执行完整工作流")
        print("  python fetch.py fetch <uid>      - 仅获取动态")
        print("  python fetch.py forward          - 处理转发抽奖")
        print("  python fetch.py interact         - 处理互动抽奖")
        print("  python fetch.py check-lottery    - 检测是否中奖")
        print("  python fetch.py check-cookie     - 检查 Cookie 是否有效")
        print("  python fetch.py follow          - 参与关注动态流中的抽奖")
        print("  python fetch.py random [N]       - 随机转发 N 条热门动态（默认 3）")
        print("  python fetch.py clean [--days N] [--confirm] - 清理 N 天前的旧动态（默认 30）")
        print("  python login_qrcode.py            - 扫码登录（替代手动复制 cookie）")
        return

    mode = sys.argv[1]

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
    elif mode == "follow":
        asyncio.run(cmd_follow())
    elif mode == "random":
        count = int(sys.argv[2]) if len(sys.argv) > 2 else 3
        asyncio.run(cmd_random_interact(count))
    elif mode == "clean":
        days = 30
        confirm = False
        args = sys.argv[2:]
        i = 0
        while i < len(args):
            if args[i] == "--days" and i + 1 < len(args):
                days = int(args[i + 1])
                i += 2
            elif args[i] == "--confirm":
                confirm = True
                i += 1
            else:
                i += 1
        asyncio.run(cmd_clean(days=days, confirm=confirm))
    else:
        print(f"未知模式: {mode}")


if __name__ == "__main__":
    main()