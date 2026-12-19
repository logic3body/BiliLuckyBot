"""行为模块 CLI 服务：计划、预览、状态与会话入口"""

import random
from datetime import date, datetime

from ..bili_client import BiliClient
from ..utils import ensure_credential
from .actions import ActionService, ACTION_ORDER
from .content import ContentService
from .context import SessionApi
from .engine import BehaviorEngine
from .errors import ApiLimitExceeded, CircuitBroken, sanitize_error
from .planner import BehaviorPlanner
from .profile import ProfileService
from .repository import BehaviorRepository
from .settings import (
    ACTION_KEYS,
    DAILY_API_LIMIT,
    effective_targets,
)
from .timeutil import date_str, local_now


def _print_plan(plan: dict, sessions: list[dict]):
    print(f"日期: {plan['plan_date']}  状态: {plan['status']}")
    targets = plan.get("targets", {})
    print(
        "每日目标: "
        + " ".join(f"{key}={targets.get(key, 0)}" for key in ACTION_KEYS)
    )
    if not sessions:
        print("暂无会话")
        return
    print("会话计划:")
    for session in sessions:
        start = session["planned_start"][11:16]
        end = session["planned_end"][11:16]
        print(
            f"  #{session['id']} {start}-{end} "
            f"时长 {session['target_duration']} 秒 "
            f"状态 {session['status']}"
            + (f" ({session['end_reason']})" if session.get("end_reason") else "")
        )


def behavior_plan(settings, target_date: str | None = None) -> int:
    if target_date:
        try:
            date.fromisoformat(target_date)
        except ValueError:
            print(f"无效日期: {target_date}，格式应为 YYYY-MM-DD")
            return 1
    else:
        target_date = date_str(local_now())
    repo = BehaviorRepository()
    try:
        planner = BehaviorPlanner(repo, settings, rng=random.Random())
        now = local_now()
        plan, sessions = planner.ensure_daily_plan(target_date, now)
        _print_plan(plan, sessions)
        return 0
    finally:
        repo.close()


def behavior_status(settings) -> int:
    repo = BehaviorRepository()
    try:
        now = local_now()
        plan_date = date_str(now)
        plan = repo.get_plan(plan_date)
        print(f"今日: {plan_date}  行为开关: {'开启' if settings.enabled else '关闭'}")
        profile = repo.get_profile_for_date(plan_date) or repo.get_latest_profile()
        if plan is None:
            print("今日尚未生成计划，请运行: fetch.py behavior plan")
        else:
            sessions = repo.list_sessions(plan_date)
            _print_plan(plan, sessions)
            cold_start = bool(profile.get("cold_start")) if profile else False
            targets = effective_targets(
                plan.get("targets", {}), settings, cold_start=cold_start
            )
            remaining = {}
            for key in ACTION_KEYS:
                if key == "view":
                    used = repo.count_daily_viewed(plan_date)
                else:
                    used = repo.count_daily_action(plan_date, key)
                remaining[key] = max(0, int(targets.get(key, 0)) - used)
            print(
                "剩余配额: "
                + " ".join(f"{key}={remaining[key]}" for key in ACTION_KEYS)
            )
            print(
                f"API 调用: {repo.get_api_calls(plan_date)}/{DAILY_API_LIMIT}，"
                f"搜索: {repo.get_search_count(plan_date)}/2"
            )
        if profile:
            print(
                f"画像: 信号 {profile.get('signal_count', 0)}，"
                f"冷启动 {'是' if profile.get('cold_start') else '否'}，"
                f"关键词 {len(profile.get('keywords', {}))}"
            )
            for name, status in (profile.get("sources") or {}).items():
                print(
                    f"  来源 {name}: ok={status.get('ok')} "
                    f"count={status.get('count')} "
                    + (f"error={status.get('error')}" if status.get("error") else "")
                )
        else:
            print("画像: 尚未生成")
        breakers = repo.active_breakers(now)
        if breakers:
            print("熔断状态:")
            for row in breakers:
                print(
                    f"  {row['breaker_type']} 原因={row['reason']} "
                    f"恢复={row.get('resume_at') or '需重新校验凭证'}"
                )
        else:
            print("熔断状态: 无")
        actions = repo.get_recent_actions(limit=10)
        if actions:
            print("最近动作:")
            for row in actions:
                print(
                    f"  {row['created_at']} {row['action']} "
                    f"{row['target_type']}:{row['target_id']} "
                    f"x{row['amount']} {row['status']}"
                    + (f" ({row['error']})" if row.get("error") else "")
                )
        return 0
    finally:
        repo.close()


async def behavior_preview(settings) -> int:
    repo = BehaviorRepository()
    try:
        now = local_now()
        plan_date = date_str(now)
        planner = BehaviorPlanner(repo, settings, rng=random.Random())
        plan, sessions = planner.ensure_daily_plan(plan_date, now)
        planned = [
            session for session in sessions
            if session["status"] == "planned"
        ]
        next_session = None
        for session in planned:
            if session["planned_start"] >= now.isoformat(timespec="seconds"):
                next_session = session
                break
        if next_session is None and planned:
            next_session = planned[0]
        if next_session:
            print(
                f"下一次会话: #{next_session['id']} "
                f"{next_session['planned_start']} - {next_session['planned_end']} "
                f"(时长 {next_session['target_duration']} 秒)"
            )
        else:
            print("下一次会话: 今日无待执行计划")

        cred = await ensure_credential()
        client = BiliClient(cred, max_retries=1)
        ctx = SessionApi(
            repo,
            plan_date,
            None,
            settings=settings,
            dry_run=True,
        )
        self_uid = str(getattr(cred, "dedeuserid", "") or "")
        profile_service = ProfileService(
            repo, settings, client, ctx.request, self_uid=self_uid
        )
        try:
            profile, _ = await profile_service.ensure_profile(plan_date, now)
        except ApiLimitExceeded:
            print("预览已停止: 已达到行为模块 API 调用上限")
            return 1
        except CircuitBroken as exc:
            print(f"预览被熔断阻断: {exc.breaker_type}")
            return 1
        cold_start = bool(profile.get("cold_start"))
        print(
            f"画像: 信号 {profile.get('signal_count', 0)}，"
            f"冷启动 {'是' if cold_start else '否'}"
        )
        for name, status in (profile.get("sources") or {}).items():
            print(
                f"  来源 {name}: ok={status.get('ok')} "
                f"count={status.get('count')} "
                + (f"error={status.get('error')}" if status.get("error") else "")
            )
        targets = effective_targets(
            plan.get("targets", {}), settings, cold_start=cold_start
        )
        remaining = {}
        for key in ACTION_KEYS:
            used = (
                repo.count_daily_viewed(plan_date)
                if key == "view"
                else repo.count_daily_action(plan_date, key)
            )
            remaining[key] = max(0, int(targets.get(key, 0)) - used)
        print(
            "剩余配额: "
            + " ".join(f"{key}={remaining[key]}" for key in ACTION_KEYS)
        )
        remaining_view = remaining["view"]
        max_items = remaining_view
        if next_session is not None:
            max_items = min(max_items, int(next_session.get("max_items") or 0))
        max_items = min(max_items, 10)
        content_service = ContentService(
            repo,
            settings,
            client,
            ctx.request,
            profile,
            random.Random(),
        )
        try:
            refresh_info = await content_service.refresh(
                now, required_count=max_items
            )
        except ApiLimitExceeded:
            print("预览已停止: 已达到行为模块 API 调用上限")
            return 1
        except CircuitBroken as exc:
            print(f"预览被熔断阻断: {exc.breaker_type}")
            return 1
        items = content_service.select_items(max_items)
        actions = ActionService(
            repo,
            settings,
            client,
            ctx.request,
            profile,
            targets,
            0,
            plan_date,
            random.Random(),
        )
        print(
            f"候选内容: {len(items)} 条（内容池可用 {refresh_info.get('available', 0)} 条）"
        )
        for index, item in enumerate(items, 1):
            probabilities = actions.probabilities(item)
            prob_text = " ".join(
                f"{name}={probabilities[name] * 100:.0f}%"
                for name in ACTION_ORDER
                if probabilities.get(name, 0) > 0
            )
            print(
                f"  {index}. [{item['item_type']}] "
                f"{item.get('title', '')[:36]} "
                f"匹配={float(item.get('match_score') or 0):.2f} "
                f"{prob_text}"
            )
        print("提示: 预览不执行任何写接口，不新增 action_log")
        return 0
    finally:
        repo.close()


async def behavior_run_session(settings, session_id: int) -> int:
    if not settings.enabled:
        print("行为模拟已通过配置或 BILI_DISABLE_JOBS 关闭")
        return 1
    repo = BehaviorRepository()
    try:
        planner = BehaviorPlanner(repo, settings)
        cred = await ensure_credential()
        client = BiliClient(cred, max_retries=1)
        engine = BehaviorEngine(repo, settings, planner, client)
        result = await engine.run_session(session_id)
        return 0 if result.get("status") == "completed" else 1
    finally:
        repo.close()


async def behavior_random(settings, count: int | None = None) -> int:
    if not settings.enabled:
        print("行为模拟已通过配置或 BILI_DISABLE_JOBS 关闭")
        return 1
    repo = BehaviorRepository()
    try:
        now = local_now()
        planner = BehaviorPlanner(repo, settings)
        plan, session = planner.create_immediate_session(count, now)
        print(f"立即执行行为会话 #{session['id']}，最多浏览 {session['max_items']} 条")
        cred = await ensure_credential()
        client = BiliClient(cred, max_retries=1)
        engine = BehaviorEngine(repo, settings, planner, client)
        result = await engine.run_session(session["id"])
        return 0 if result.get("status") == "completed" else 1
    finally:
        repo.close()


def mark_session_missed(session_id: int, reason: str = "run_lock") -> None:
    """子进程遇到运行锁冲突时将会话标记为 missed"""
    repo = BehaviorRepository()
    try:
        repo.mark_session_missed(session_id, local_now(), reason)
    finally:
        repo.close()
