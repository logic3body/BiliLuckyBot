"""全局状态汇总命令：配置、凭证、抽奖状态、任务记录与下次计划"""

from __future__ import annotations

import json
import os
import stat as stat_module
from datetime import datetime

from .config_loader import load_config
from .job_status import latest_job_runs, load_job_runs
from .paths import (
    BEHAVIOR_DB_FILE,
    CONFIG_FILE,
    CRAWLED_IDS_FILE,
    CREDENTIAL_FILE,
    PARTICIPATED_FILE,
    STATE_DB_FILE,
)
from .redact import sanitize_error
from .state import StateStore


def _credential_section() -> None:
    print("\n=== 凭证 ===")
    env_json = os.environ.get("BILI_CREDENTIAL_JSON")
    if env_json:
        print("凭证来源: 环境变量 BILI_CREDENTIAL_JSON（不会写回文件）")
        try:
            data = json.loads(env_json)
        except json.JSONDecodeError as exc:
            print(f"警告: BILI_CREDENTIAL_JSON 无法解析: {sanitize_error(exc)}")
            return
        if isinstance(data, dict) and data.get("ac_time_value"):
            print("自动刷新: 可用（包含 refresh 令牌）")
        else:
            print("自动刷新: 不可用（缺少 ac_time_value）")
        return

    if not CREDENTIAL_FILE.exists():
        print(f"credential.json: 不存在（路径 {CREDENTIAL_FILE}），请运行 python login_qrcode.py")
        return

    file_stat = CREDENTIAL_FILE.stat()
    mode = stat_module.S_IMODE(file_stat.st_mode)
    updated_at = datetime.fromtimestamp(file_stat.st_mtime)
    age_days = max(0.0, (datetime.now() - updated_at).total_seconds() / 86400)
    print(
        f"credential.json: 存在，权限 {mode:04o}，"
        f"更新于 {updated_at:%Y-%m-%d %H:%M:%S}（约 {age_days:.1f} 天前）"
    )
    try:
        with open(CREDENTIAL_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError) as exc:
        print(f"警告: 凭证文件无法解析: {sanitize_error(exc)}")
        return

    if data.get("ac_time_value"):
        print("自动刷新: 可用（包含 refresh 令牌）")
    else:
        print("自动刷新: 不可用（缺少 ac_time_value）")
    print("提示: Cookie 有效期通常约 30 天，以上天数仅按文件更新时间估算")
    if mode & 0o077:
        print(f"警告: 凭证文件权限过宽，建议执行 chmod 600 {CREDENTIAL_FILE}")


def _config_section() -> None:
    print("=== 配置 ===")
    if not CONFIG_FILE.exists():
        print("config.py: 不存在")
        return
    print("config.py: 存在")
    try:
        user_config = load_config()
    except Exception as exc:
        print(f"警告: 配置加载失败: {sanitize_error(exc)}")
        return
    sckey = getattr(user_config, "SERVERCHAN_SCKEY", "") or ""
    print(f"Server酱推送: {'已配置' if sckey else '未配置'}")
    target_uid = getattr(user_config, "TARGET_UID", None)
    target_uids = getattr(user_config, "TARGET_UIDS", []) or []
    print(f"目标账号: 主 UID {target_uid or '未配置'}，额外 {len(target_uids)} 个")


def _state_section() -> None:
    print("\n=== 抽奖状态 ===")
    if not STATE_DB_FILE.exists():
        print("state.db: 尚未生成")
        return
    with StateStore(STATE_DB_FILE) as store:
        stats = store.stats()
    print(
        f"已参与: {stats['participated']}  "
        f"失败待重试: {stats['failed_pending']}  "
        f"失败已耗尽: {stats['failed_exhausted']}  "
        f"已跳过: {stats['skipped']}"
    )
    discovered = stats.get("discovered", {})
    print(
        "候选来源: "
        + " ".join(
            f"{name}={discovered.get(name, 0)}"
            for name in ("candidate", "enabled", "ignored")
        )
        + f"  来源游标: {stats['cursors']}"
    )
    if stats.get("last_updated"):
        print(f"最近参与记录更新: {stats['last_updated']}")
    if stats.get("recent_failures"):
        print("最近失败:")
        for row in stats["recent_failures"]:
            print(
                f"  {row['updated_at']} {row['dyn_id']} {row['action'] or '-'} "
                f"第 {row['attempts']} 次: {row['last_error'] or '无错误信息'}"
            )
    legacy_files = [
        path.name
        for path in (PARTICIPATED_FILE, CRAWLED_IDS_FILE)
        if path.exists()
    ]
    if legacy_files:
        print(
            f"提示: 检测到旧状态文件 {', '.join(legacy_files)}，"
            "可运行 python fetch.py migrate --confirm 归档"
        )


def _job_section() -> None:
    print("\n=== 最近任务 ===")
    runs = load_job_runs(limit=50)
    if not runs:
        print("暂无运行记录（调度器启动后会自动记录）")
        return
    for name, run in latest_job_runs(runs).items():
        status_text = "成功" if run.get("status") == "success" else "失败"
        print(
            f"{name:<16} {status_text}  退出码 {run.get('exit_code', '?')}  "
            f"开始 {run.get('started_at', '?')}  "
            f"耗时 {run.get('duration_seconds', 0):.1f}s"
        )


def _schedule_section() -> None:
    print("\n=== 下次计划 ===")
    import scheduler

    now = datetime.now()
    jobs = scheduler.build_jobs()
    if jobs:
        for job in jobs:
            next_run = scheduler.next_run_for(job, now)
            print(f"{job.name:<16} {next_run:%Y-%m-%d %H:%M:%S}")
    else:
        print("固定任务: 全部已禁用")

    from bilibili_lottery.behavior.repository import BehaviorRepository
    from bilibili_lottery.behavior.settings import load_settings
    from bilibili_lottery.behavior.timeutil import to_local_naive

    settings = load_settings()
    if not settings.enabled:
        print("account-behavior: 已关闭")
        return
    if not BEHAVIOR_DB_FILE.exists():
        print("account-behavior: 尚未生成行为数据库")
        return
    repo = BehaviorRepository()
    try:
        session = repo.next_planned_session(to_local_naive(now))
    finally:
        repo.close()
    if session:
        print(
            f"account-behavior: 下一次会话 "
            f"{session['planned_start']} (#{session['id']})"
        )
    else:
        print("account-behavior: 尚未生成今日之后的会话计划")


def cmd_status() -> int:
    """打印离线状态汇总，不发起任何外部网络请求"""
    _config_section()
    _credential_section()
    _state_section()
    _job_section()
    _schedule_section()
    return 0
