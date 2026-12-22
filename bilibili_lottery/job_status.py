"""调度任务运行记录与失败告警（本地 JSON，供 status 命令查看）"""

from __future__ import annotations

import json
import pathlib
from datetime import datetime

from .paths import JOB_RUNS_FILE
from .redact import sanitize_error
from .utils import atomic_write_json, serverchan_push

MAX_JOB_RUNS = 100


def load_job_runs(
    limit: int = 20,
    path: pathlib.Path = JOB_RUNS_FILE,
) -> list[dict]:
    """读取最近的任务运行记录，新的在前"""
    path = pathlib.Path(path)
    if not path.exists():
        return []
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError):
        return []
    runs = data.get("runs", []) if isinstance(data, dict) else []
    valid = [item for item in runs if isinstance(item, dict)]
    return valid[: max(0, int(limit))]


def record_job_run(
    job_name: str,
    exit_code: int,
    started_at: datetime | None = None,
    finished_at: datetime | None = None,
    args: tuple[str, ...] | list[str] = (),
    path: pathlib.Path = JOB_RUNS_FILE,
    max_entries: int = MAX_JOB_RUNS,
) -> dict:
    """追加一条任务运行记录，保留最近 max_entries 条"""
    started_at = started_at or datetime.now()
    finished_at = finished_at or datetime.now()
    duration = max(0.0, (finished_at - started_at).total_seconds())
    entry = {
        "job": str(job_name),
        "args": list(args),
        "exit_code": int(exit_code),
        "status": "success" if int(exit_code) == 0 else "failed",
        "started_at": started_at.isoformat(timespec="seconds"),
        "finished_at": finished_at.isoformat(timespec="seconds"),
        "duration_seconds": round(duration, 1),
    }
    runs = load_job_runs(limit=max_entries - 1, path=path)
    runs.insert(0, entry)
    atomic_write_json(path, {"runs": runs[:max_entries]})
    return entry


def latest_job_runs(runs: list[dict]) -> dict[str, dict]:
    """按任务名取最近一次运行记录"""
    latest = {}
    for run in runs:
        name = run.get("job")
        if name and name not in latest:
            latest[name] = run
    return latest


def notify_job_failure(
    job_name: str,
    exit_code: int,
    duration_seconds: float = 0.0,
) -> bool:
    """任务失败时通过 Server 酱推送告警；未配置或发送失败返回 False"""
    try:
        from .config_loader import load_config

        user_config = load_config()
    except Exception as exc:
        print(f"加载配置失败，无法推送任务告警: {sanitize_error(exc)}")
        return False

    sckey = getattr(user_config, "SERVERCHAN_SCKEY", "") or ""
    if not sckey:
        return False

    title = f"B站抽奖任务失败: {job_name}"
    content = (
        f"任务 {job_name} 执行失败\n"
        f"退出码: {exit_code}\n"
        f"耗时: {duration_seconds:.1f} 秒\n"
        "请检查 docker compose logs 或本地日志"
    )
    success = serverchan_push(sckey, title, content)
    if not success:
        print(f"任务 {job_name} 失败告警推送失败")
    return success
