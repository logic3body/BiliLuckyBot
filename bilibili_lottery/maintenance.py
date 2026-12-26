"""磁盘维护命令：清理旧日志并压缩 SQLite 数据库"""

from __future__ import annotations

import pathlib
import sqlite3

from .paths import BEHAVIOR_DB_FILE, STATE_DB_FILE
from .redact import sanitize_error
from .state import StateStore
from .utils import clean_old_logs


def _sqlite_sizes(path: pathlib.Path) -> int:
    total = 0
    for suffix in ("", "-wal", "-shm"):
        candidate = pathlib.Path(f"{path}{suffix}")
        if candidate.exists():
            total += candidate.stat().st_size
    return total


def maintain_sqlite(path: pathlib.Path) -> dict:
    """合并 WAL 并 VACUUM 指定 SQLite 数据库"""
    path = pathlib.Path(path)
    if not path.exists():
        return {"path": path, "skipped": True}
    before = _sqlite_sizes(path)
    conn = sqlite3.connect(path, timeout=30, isolation_level=None)
    try:
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("VACUUM")
    finally:
        conn.close()
    after = _sqlite_sizes(path)
    return {
        "path": path,
        "skipped": False,
        "before_bytes": before,
        "after_bytes": after,
    }


def cmd_maintenance() -> int:
    """清理旧日志、行为数据库过期明细并压缩数据库文件"""
    removed_logs = clean_old_logs()
    print(f"已清理旧日志: {removed_logs} 个")

    if BEHAVIOR_DB_FILE.exists():
        from .behavior.repository import BehaviorRepository

        repo = BehaviorRepository(BEHAVIOR_DB_FILE)
        try:
            cleanup = repo.cleanup()
        finally:
            repo.close()
        print(
            "行为库清理: "
            f"内容池 {cleanup['content_deleted']} 条，"
            f"会话明细 {cleanup['session_items_deleted']} 条"
        )
    else:
        print("行为库清理: behavior.db 不存在")

    if STATE_DB_FILE.exists():
        try:
            with StateStore(STATE_DB_FILE) as store:
                state_cleanup = store.cleanup()
            print(
                "状态库清理: "
                f"来源动态 {state_cleanup['source_deleted']} 条，"
                f"候选动态 {state_cleanup['candidate_deleted']} 条"
            )
        except sqlite3.Error as exc:
            print(f"状态库清理失败: {sanitize_error(exc)}")
    else:
        print("状态库清理: state.db 不存在")

    for path in (STATE_DB_FILE, BEHAVIOR_DB_FILE):
        try:
            result = maintain_sqlite(path)
        except sqlite3.Error as exc:
            print(f"数据库压缩失败 {path}: {sanitize_error(exc)}")
            continue
        if result["skipped"]:
            print(f"数据库压缩跳过: {path} 不存在")
            continue
        before = result["before_bytes"] / 1024
        after = result["after_bytes"] / 1024
        print(f"数据库压缩: {path.name} {before:.1f} KB -> {after:.1f} KB")
    return 0
