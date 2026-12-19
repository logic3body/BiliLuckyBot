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

PROJECT_ROOT = Path(__file__).resolve().parent
FETCH_SCRIPT = PROJECT_ROOT / "fetch.py"


@dataclass(frozen=True)
class ScheduledJob:
    name: str
    args: tuple[str, ...]
    times: tuple[tuple[int, int], ...]
    day_of_month: int | None = None


DEFAULT_JOBS: tuple[ScheduledJob, ...] = (
    ScheduledJob("check-cookie", ("check-cookie",), ((14, 50),)),
    ScheduledJob("run", ("run",), ((10, 0),)),
    ScheduledJob("check-lottery", ("check-lottery",), ((9, 0), (21, 0))),
    ScheduledJob("random-interact", ("random", "3"), ((9, 0), (14, 0), (20, 0))),
    ScheduledJob("follow", ("follow",), ((12, 0),)),
    ScheduledJob("clean", ("clean", "--days", "30", "--confirm"), ((3, 0),), day_of_month=1),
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
        result = subprocess.run(command, cwd=PROJECT_ROOT)
        code = result.returncode
    except Exception as exc:
        print(f"[调度器] 启动任务 {job.name} 失败: {exc}", flush=True)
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


def run_scheduler(jobs: list[ScheduledJob]):
    """常驻循环，按时间顺序依次执行任务"""
    if not jobs:
        print("没有启用的定时任务，调度器退出", flush=True)
        return 1

    stop_event = threading.Event()

    def handle_stop(signum, frame):
        print(f"\n[调度器] 收到退出信号 {signum}，等待当前任务结束后退出", flush=True)
        stop_event.set()

    signal.signal(signal.SIGTERM, handle_stop)
    signal.signal(signal.SIGINT, handle_stop)

    print("[调度器] 已启动，当前任务计划:", flush=True)
    print_schedule(jobs)
    sys.stdout.flush()

    next_runs = {job.name: next_run_for(job, datetime.now()) for job in jobs}
    while not stop_event.is_set():
        now = datetime.now()
        due = [job for job in jobs if next_runs[job.name] <= now]
        if due:
            for job in due:
                if stop_event.is_set():
                    break
                execute_job(job)
                next_runs[job.name] = next_run_for(job, datetime.now())
            continue

        wait_seconds = min(
            (next_runs[job.name] - now).total_seconds()
            for job in jobs
        )
        stop_event.wait(min(max(wait_seconds, 0.5), 30.0))
    print("[调度器] 已退出", flush=True)
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="bilibili-lottery 常驻定时调度器")
    parser.add_argument("--list", action="store_true", help="打印任务计划后退出")
    args = parser.parse_args(argv)
    jobs = build_jobs()
    if args.list:
        print_schedule(jobs)
        return 0
    return run_scheduler(jobs)


if __name__ == "__main__":
    raise SystemExit(main())
