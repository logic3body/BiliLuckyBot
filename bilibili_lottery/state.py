"""抽奖参与状态存储（SQLite，支持失败重试与并发安全）"""

import json
import pathlib
import sqlite3
from datetime import datetime

from .paths import PARTICIPATED_FILE, STATE_DB_FILE

STATUS_PARTICIPATED = "participated"
STATUS_FAILED = "failed"
STATUS_SKIPPED = "skipped"

SCHEMA = """
CREATE TABLE IF NOT EXISTS participations (
    dyn_id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    action TEXT NOT NULL DEFAULT '',
    author_uid TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class StateStore:
    """记录每条动态的处理状态

    - participated：已成功参与，永久跳过
    - failed：处理失败，未达到重试上限前允许再次处理
    - skipped：明确跳过，永久跳过
    """

    def __init__(self, db_path: pathlib.Path = STATE_DB_FILE, max_attempts: int = 3):
        self.db_path = pathlib.Path(db_path)
        self.max_attempts = max_attempts
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path, timeout=30)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute(SCHEMA)
        self._conn.commit()

    def close(self):
        self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()

    def get(self, dyn_id: str) -> dict | None:
        row = self._conn.execute(
            "SELECT * FROM participations WHERE dyn_id = ?", (str(dyn_id),)
        ).fetchone()
        return dict(row) if row else None

    def should_process(self, dyn_id: str) -> bool:
        """是否应该处理该动态（未处理过，或失败且未超重试次数）"""
        record = self.get(dyn_id)
        if record is None:
            return True
        if record["status"] == STATUS_FAILED:
            return record["attempts"] < self.max_attempts
        return False

    def skip_ids(self) -> set:
        """所有无需再处理、可在拉取阶段直接跳过的动态 ID"""
        rows = self._conn.execute(
            """
            SELECT dyn_id FROM participations
            WHERE status IN (?, ?)
               OR (status = ? AND attempts >= ?)
            """,
            (
                STATUS_PARTICIPATED,
                STATUS_SKIPPED,
                STATUS_FAILED,
                self.max_attempts,
            ),
        ).fetchall()
        return {row["dyn_id"] for row in rows}

    def mark_participated(
        self,
        dyn_id: str,
        action: str = "",
        author_uid=None,
        url: str = "",
    ):
        now = _now()
        self._conn.execute(
            """
            INSERT INTO participations
                (dyn_id, status, action, author_uid, url, attempts,
                 last_error, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 1, NULL, ?, ?)
            ON CONFLICT(dyn_id) DO UPDATE SET
                status = excluded.status,
                action = CASE WHEN excluded.action != '' THEN excluded.action ELSE participations.action END,
                author_uid = CASE WHEN excluded.author_uid != '' THEN excluded.author_uid ELSE participations.author_uid END,
                url = CASE WHEN excluded.url != '' THEN excluded.url ELSE participations.url END,
                attempts = participations.attempts + 1,
                last_error = NULL,
                updated_at = excluded.updated_at
            """,
            (
                str(dyn_id),
                STATUS_PARTICIPATED,
                action,
                "" if author_uid is None else str(author_uid),
                url,
                now,
                now,
            ),
        )
        self._conn.commit()

    def mark_failed(
        self,
        dyn_id: str,
        error: str,
        action: str = "",
        author_uid=None,
        url: str = "",
    ):
        now = _now()
        self._conn.execute(
            """
            INSERT INTO participations
                (dyn_id, status, action, author_uid, url, attempts,
                 last_error, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?)
            ON CONFLICT(dyn_id) DO UPDATE SET
                status = excluded.status,
                action = CASE WHEN excluded.action != '' THEN excluded.action ELSE participations.action END,
                author_uid = CASE WHEN excluded.author_uid != '' THEN excluded.author_uid ELSE participations.author_uid END,
                url = CASE WHEN excluded.url != '' THEN excluded.url ELSE participations.url END,
                attempts = participations.attempts + 1,
                last_error = excluded.last_error,
                updated_at = excluded.updated_at
            """,
            (
                str(dyn_id),
                STATUS_FAILED,
                action,
                "" if author_uid is None else str(author_uid),
                url,
                str(error),
                now,
                now,
            ),
        )
        self._conn.commit()

    def mark_skipped(
        self,
        dyn_id: str,
        reason: str = "",
        action: str = "",
        author_uid=None,
        url: str = "",
    ):
        now = _now()
        self._conn.execute(
            """
            INSERT INTO participations
                (dyn_id, status, action, author_uid, url, attempts,
                 last_error, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?)
            ON CONFLICT(dyn_id) DO UPDATE SET
                status = excluded.status,
                action = CASE WHEN excluded.action != '' THEN excluded.action ELSE participations.action END,
                author_uid = CASE WHEN excluded.author_uid != '' THEN excluded.author_uid ELSE participations.author_uid END,
                url = CASE WHEN excluded.url != '' THEN excluded.url ELSE participations.url END,
                last_error = excluded.last_error,
                updated_at = excluded.updated_at
            """,
            (
                str(dyn_id),
                STATUS_SKIPPED,
                action,
                "" if author_uid is None else str(author_uid),
                url,
                reason or None,
                now,
                now,
            ),
        )
        self._conn.commit()

    def import_legacy(self, path: pathlib.Path = PARTICIPATED_FILE) -> int:
        """把旧版 participated.json 导入为已参与记录，返回导入条数

        使用 INSERT OR IGNORE，可重复调用。
        """
        path = pathlib.Path(path)
        if not path.exists():
            return 0
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError):
            return 0

        ids = [str(i) for i in data.get("ids", []) if i]
        if not ids:
            return 0

        now = _now()
        before = self._conn.total_changes
        self._conn.executemany(
            """
            INSERT OR IGNORE INTO participations
                (dyn_id, status, action, author_uid, url, attempts,
                 last_error, created_at, updated_at)
            VALUES (?, ?, 'legacy', '', '', 1, NULL, ?, ?)
            """,
            [(dyn_id, STATUS_PARTICIPATED, now, now) for dyn_id in ids],
        )
        self._conn.commit()
        return self._conn.total_changes - before
