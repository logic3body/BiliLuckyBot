"""容器内常驻定时调度器，替代青龙面板的外部定时任务"""

from __future__ import annotations

import argparse
import calendar
import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from bilibili_lottery.redact import sanitize_error

PROJECT_ROOT = Path(__file__).resolve().parent
FETCH_SCRIPT = PROJECT_ROOT / "fetch.py"
BEHAVIOR_SESSION_TIMEOUT = 1800


@dataclass(frozen=True)
class ScheduledJob:
    name: str
    args: tuple[str, ...]
    times: tuple[tuple[int, int], ...]
    day_of_month: int | None = None
    timeout: float = 1800.0


DEFAULT_JOBS: tuple[ScheduledJob, ...] = (
    ScheduledJob("check-cookie", ("check-cookie",), ((14, 50),), timeout=300),
    ScheduledJob("run", ("run",), ((10, 0),), timeout=1800),
    ScheduledJob(
        "check-lottery", ("check-lottery",), ((9, 0), (21, 0)), timeout=300
    ),
    ScheduledJob("follow", ("follow",), ((12, 0),), timeout=1800),
    ScheduledJob(
        "clean",
        ("clean", "--days", "90", "--limit", "50", "--confirm"),
        ((3, 0),),
        day_of_month=1,
        timeout=3600,
    ),
    ScheduledJob(
        "maintenance",
        ("maintenance",),
        ((4, 0),),
        day_of_month=1,
        timeout=1800,
    ),
)


def next_run_for(job: ScheduledJob, now: datetime) -> datetime:
    """计算任务在 now 之后的下一次执行时间"""
    if not job.times:
        raise ValueError(f"任务 {job.name} 未配置执行时间")

    if job.day_of_month is None:
        candidates = []
        for hour, minute in job.times:
            candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if candidate <= now:
                candidate += timedelta(days=1)
            candidates.append(candidate)
        return min(candidates)

    day = min(job.day_of_month, calendar.monthrange(now.year, now.month)[1])
    for hour, minute in sorted(job.times):
        candidate = now.replace(
            day=day, hour=hour, minute=minute, second=0, microsecond=0
        )
        if candidate > now:
            return candidate

    year = now.year + (1 if now.month == 12 else 0)
    month = 1 if now.month == 12 else now.month + 1
    day = min(job.day_of_month, calendar.monthrange(year, month)[1])
    hour, minute = min(job.times)
    return now.replace(
        year=year, month=month, day=day,
        hour=hour, minute=minute, second=0, microsecond=0,
    )


def build_jobs(env=None) -> list[ScheduledJob]:
    """构建启用的任务列表，支持 BILI_DISABLE_JOBS 逗号分隔禁用"""
    env = os.environ if env is None else env
    disabled = {
        name.strip()
        for name in str(env.get("BILI_DISABLE_JOBS", "")).split(",")
        if name.strip()
    }
    return [job for job in DEFAULT_JOBS if job.name not in disabled]


def _load_behavior_runtime(env=None):
    """加载行为运行组件，关闭时返回 None"""
    from bilibili_lottery.behavior.planner import BehaviorPlanner
    from bilibili_lottery.behavior.repository import BehaviorRepository
    from bilibili_lottery.behavior.settings import load_settings

    settings = load_settings(env=env)
    if not settings.enabled:
        return None
    repo = BehaviorRepository()
    planner = BehaviorPlanner(repo, settings)
    return settings, repo, planner


_MISSING = object()


def print_behavior_schedule(
    now: datetime | None = None,
    env=None,
    runtime=_MISSING,
):
    """打印行为开关状态和下一次计划会话"""
    loaded_here = runtime is _MISSING
    if loaded_here:
        runtime = _load_behavior_runtime(env=env)
    if runtime is None:
        print("account-behavior 开关: 已关闭")
        return
    _, repo, planner = runtime
    local_now = now or datetime.now()
    try:
        plan_date = local_now.strftime("%Y-%m-%d")
        planner.ensure_daily_plan(plan_date, local_now)
        next_session = planner.next_planned_session(local_now)
        if next_session:
            print(
                f"account-behavior 开关: 已启用  下一次会话: "
                f"{next_session['planned_start']} (#{next_session['id']})"
            )
        else:
            print("account-behavior 开关: 已启用  下一次会话: 无")
    finally:
        if loaded_here:
            repo.close()


def execute_behavior_session(session_id: int) -> int:
    """在子进程中执行指定行为会话"""
    command = [
        sys.executable,
        str(FETCH_SCRIPT),
        "behavior",
        "run-session",
        "--session-id",
        str(int(session_id)),
    ]
    print(
        f"\n[调度器] {datetime.now():%Y-%m-%d %H:%M:%S} 执行 account-behavior: "
        f"{' '.join(command)}",
        flush=True,
    )
    started = time.monotonic()
    try:
        result = subprocess.run(
            command, cwd=PROJECT_ROOT, timeout=BEHAVIOR_SESSION_TIMEOUT
        )
        code = result.returncode
    except subprocess.TimeoutExpired:
        print(
            f"[调度器] account-behavior 超时（{BEHAVIOR_SESSION_TIMEOUT} 秒），已终止",
            flush=True,
        )
        code = 124
    except Exception as exc:
        print(f"[调度器] 启动任务 account-behavior 失败: {sanitize_error(exc)}", flush=True)
        code = 1
    elapsed = time.monotonic() - started
    print(
        f"[调度器] account-behavior 结束，退出码 {code}，耗时 {elapsed:.1f} 秒",
        flush=True,
    )
    return code


def _run_behavior_if_due(repo, now: datetime, executor=None) -> bool:
    """到期则标记 running 并执行行为会话，收尾不覆盖 missed"""
    repo.mark_missed_sessions(now, grace_minutes=15)
    due = repo.next_due_session(now)
    if due is None:
        return False
    session = repo.mark_session_running(due["id"], now)
    if session is None or session.get("status") != "running":
        return True
    code = (executor or execute_behavior_session)(due["id"])
    status = "completed" if code == 0 else "failed"
    reason = "completed" if code == 0 else f"exit_{code}"
    repo.finish_session(
        due["id"],
        status,
        datetime.now(),
        reason,
        only_if_running=True,
    )
    return True


def execute_job(job: ScheduledJob) -> int:
    """执行单个任务并返回子进程退出码"""
    command = [sys.executable, str(FETCH_SCRIPT), *job.args]
    print(
        f"\n[调度器] {datetime.now():%Y-%m-%d %H:%M:%S} 执行 {job.name}: "
        f"{' '.join(command)}",
        flush=True,
    )
    started = time.monotonic()
    try:
        result = subprocess.run(
            command, cwd=PROJECT_ROOT, timeout=job.timeout
        )
        code = result.returncode
    except subprocess.TimeoutExpired:
        print(
            f"[调度器] 任务 {job.name} 超时（{job.timeout:.0f} 秒），已终止",
            flush=True,
        )
        code = 124
    except Exception as exc:
        print(f"[调度器] 启动任务 {job.name} 失败: {sanitize_error(exc)}", flush=True)
        code = 1
    elapsed = time.monotonic() - started
    print(
        f"[调度器] {job.name} 结束，退出码 {code}，耗时 {elapsed:.1f} 秒",
        flush=True,
    )
    return code


def print_schedule(jobs: list[ScheduledJob], now: datetime | None = None):
    """打印任务及下一次执行时间"""
    now = now or datetime.now()
    if not jobs:
        print("没有启用的定时任务")
        return
    for job in jobs:
        next_run = next_run_for(job, now)
        print(f"{job.name:<16} 下次执行: {next_run:%Y-%m-%d %H:%M:%S}  参数: {' '.join(job.args)}")


def run_scheduler(
    jobs: list[ScheduledJob],
    *,
    behavior_runtime=_MISSING,
    now_fn=None,
    execute_behavior_fn=None,
    record_job_run_fn=None,
    notify_job_failure_fn=None,
):
    """常驻循环，固定任务优先，随后按计划执行动态行为会话"""
    if behavior_runtime is _MISSING:
        behavior_runtime = _load_behavior_runtime()
    if not jobs and behavior_runtime is None:
        print("没有启用的定时任务，调度器退出", flush=True)
        return 1

    now_fn = now_fn or datetime.now
    from bilibili_lottery.behavior.timeutil import date_str, to_local_naive

    stop_event = threading.Event()

    def handle_stop(signum, frame):
        print(f"\n[调度器] 收到退出信号 {signum}，等待当前任务结束后退出", flush=True)
        stop_event.set()

    signal.signal(signal.SIGTERM, handle_stop)
    signal.signal(signal.SIGINT, handle_stop)

    start_now = now_fn()
    print("[调度器] 已启动，当前任务计划:", flush=True)
    if jobs:
        print_schedule(jobs, start_now)
    behavior_date = None
    if behavior_runtime is not None:
        _, repo, planner = behavior_runtime
        behavior_now = to_local_naive(start_now)
        behavior_date = date_str(behavior_now)
        planner.ensure_daily_plan(behavior_date, behavior_now)
        repo.mark_stale_running_failed(behavior_now, 30)
        print_behavior_schedule(now=behavior_now, runtime=behavior_runtime)
    else:
        print("account-behavior 开关: 已关闭")
    sys.stdout.flush()

    next_runs = {job.name: next_run_for(job, start_now) for job in jobs}
    try:
        while not stop_event.is_set():
            now = now_fn()
            due = [job for job in jobs if next_runs[job.name] <= now]
            if due:
                for job in due:
                    if stop_event.is_set():
                        break
                    started_at = now_fn()
                    code = execute_job(job)
                    finished_at = now_fn()
                    if record_job_run_fn is not None:
                        try:
                            record_job_run_fn(
                                job.name,
                                code,
                                started_at,
                                finished_at,
                                job.args,
                            )
                        except Exception as exc:
                            print(f"[调度器] 记录任务 {job.name} 运行状态失败: {sanitize_error(exc)}", flush=True)
                    if code != 0 and notify_job_failure_fn is not None:
                        try:
                            duration = max(
                                0.0, (finished_at - started_at).total_seconds()
                            )
                            notify_job_failure_fn(job.name, code, duration)
                        except Exception as exc:
                            print(f"[调度器] 推送任务 {job.name} 失败告警失败: {sanitize_error(exc)}", flush=True)
                    next_runs[job.name] = next_run_for(job, now_fn())
                continue

            behavior_next = None
            if behavior_runtime is not None:
                _, repo, planner = behavior_runtime
                behavior_now = to_local_naive(now)
                current_date = date_str(behavior_now)
                if current_date != behavior_date:
                    behavior_date = current_date
                    planner.ensure_daily_plan(behavior_date, behavior_now)
                    repo.mark_stale_running_failed(behavior_now, 30)
                if _run_behavior_if_due(
                    repo, behavior_now, executor=execute_behavior_fn
                ):
                    continue
                next_session = repo.next_planned_session(behavior_now)
                if next_session:
                    behavior_next = datetime.fromisoformat(
                        next_session["planned_start"]
                    )

            waits = [
                (next_runs[job.name] - now).total_seconds()
                for job in jobs
            ]
            if behavior_next is not None:
                waits.append((behavior_next - now).total_seconds())
            if not waits:
                waits = [30.0]
            wait_seconds = min(waits)
            stop_event.wait(min(max(wait_seconds, 0.5), 30.0))
    finally:
        if behavior_runtime is not None and behavior_runtime is not _MISSING:
            try:
                behavior_runtime[1].close()
            except Exception:
                pass
    print("[调度器] 已退出", flush=True)
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="bilibili-lottery 常驻定时调度器")
    parser.add_argument("--list", action="store_true", help="打印任务计划后退出")
    args = parser.parse_args(argv)
    jobs = build_jobs()
    if args.list:
        print_schedule(jobs)
        runtime = _load_behavior_runtime()
        try:
            print_behavior_schedule(now=datetime.now(), runtime=runtime)
        finally:
            if runtime is not None:
                runtime[1].close()
        return 0
    from bilibili_lottery.job_status import notify_job_failure, record_job_run

    return run_scheduler(
        jobs,
        record_job_run_fn=record_job_run,
        notify_job_failure_fn=notify_job_failure,
    )


if __name__ == "__main__":
    raise SystemExit(main())
