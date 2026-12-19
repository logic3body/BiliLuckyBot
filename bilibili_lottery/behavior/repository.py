"""行为模块独立 SQLite 仓储"""

import json
import pathlib
import sqlite3
from datetime import datetime, timedelta

from .. import paths as project_paths
from .settings import (
    CONTENT_POOL_LIMIT,
    CONTENT_RETENTION_DAYS,
    PROFILE_SNAPSHOT_LIMIT,
    SESSION_DETAIL_RETENTION_DAYS,
)
from .timeutil import date_str, local_now, to_db

SCHEMA = """
CREATE TABLE IF NOT EXISTS profile_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    snapshot_date TEXT NOT NULL UNIQUE,
    profile_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    valid INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS content_pool (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_type TEXT NOT NULL,
    content_id TEXT NOT NULL,
    bvid TEXT NOT NULL DEFAULT '',
    aid TEXT NOT NULL DEFAULT '',
    cid TEXT NOT NULL DEFAULT '',
    dynamic_id TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    author_uid TEXT NOT NULL DEFAULT '',
    author_name TEXT NOT NULL DEFAULT '',
    tid INTEGER NOT NULL DEFAULT 0,
    tags_json TEXT NOT NULL DEFAULT '[]',
    duration INTEGER NOT NULL DEFAULT 0,
    published_at TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    score REAL NOT NULL DEFAULT 0,
    match_score REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'available',
    first_seen TEXT NOT NULL,
    consumed_at TEXT,
    extra_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE(item_type, content_id)
);

CREATE TABLE IF NOT EXISTS daily_plans (
    plan_date TEXT PRIMARY KEY,
    targets_json TEXT NOT NULL,
    api_calls INTEGER NOT NULL DEFAULT 0,
    search_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'planned',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_date TEXT NOT NULL,
    planned_start TEXT NOT NULL,
    planned_end TEXT NOT NULL,
    target_duration INTEGER NOT NULL,
    max_items INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'planned',
    started_at TEXT,
    ended_at TEXT,
    end_reason TEXT,
    api_calls INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS session_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL,
    browse_order INTEGER NOT NULL,
    item_type TEXT NOT NULL,
    content_id TEXT NOT NULL,
    watch_mode TEXT NOT NULL DEFAULT '',
    planned_watch_seconds INTEGER NOT NULL DEFAULT 0,
    reported_progress INTEGER NOT NULL DEFAULT 0,
    report_status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL,
    UNIQUE(session_id, item_type, content_id),
    UNIQUE(session_id, browse_order)
);

CREATE TABLE IF NOT EXISTS action_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER,
    target_type TEXT NOT NULL,
    target_id TEXT NOT NULL,
    action TEXT NOT NULL,
    amount INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL,
    error TEXT,
    comment_text TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(target_type, target_id, action)
);

CREATE TABLE IF NOT EXISTS circuit_breaker (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    breaker_type TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    active_at TEXT NOT NULL,
    resume_at TEXT,
    cleared_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_content_status ON content_pool(status, score);
CREATE INDEX IF NOT EXISTS idx_sessions_date ON sessions(session_date, planned_start);
CREATE INDEX IF NOT EXISTS idx_actions_created ON action_log(created_at);
CREATE INDEX IF NOT EXISTS idx_breakers_type ON circuit_breaker(breaker_type, cleared_at);
"""


class BehaviorRepository:
    """behavior.db 访问层，所有写入使用短事务自动提交"""

    def __init__(
        self,
        db_path: pathlib.Path | None = None,
        busy_timeout_ms: int = 10000,
    ):
        if db_path is None:
            db_path = project_paths.BEHAVIOR_DB_FILE
        self.db_path = pathlib.Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path, timeout=30)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    def close(self):
        self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()

    # ── 画像快照 ─────────────────────────────────────────────

    def save_profile(self, snapshot_date: str, profile: dict, now=None) -> None:
        now = now or local_now()
        payload = json.dumps(profile, ensure_ascii=False)
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO profile_snapshots
                    (snapshot_date, profile_json, created_at, valid)
                VALUES (?, ?, ?, 1)
                ON CONFLICT(snapshot_date) DO UPDATE SET
                    profile_json = excluded.profile_json,
                    created_at = excluded.created_at,
                    valid = 1
                """,
                (snapshot_date, payload, to_db(now)),
            )
            self._conn.execute(
                """
                DELETE FROM profile_snapshots
                WHERE id NOT IN (
                    SELECT id FROM profile_snapshots
                    WHERE valid = 1
                    ORDER BY created_at DESC, id DESC
                    LIMIT ?
                )
                """,
                (PROFILE_SNAPSHOT_LIMIT,),
            )

    def get_profile_for_date(self, snapshot_date: str) -> dict | None:
        row = self._conn.execute(
            """
            SELECT profile_json FROM profile_snapshots
            WHERE snapshot_date = ? AND valid = 1
            ORDER BY id DESC LIMIT 1
            """,
            (snapshot_date,),
        ).fetchone()
        return json.loads(row["profile_json"]) if row else None

    def get_latest_profile(self) -> dict | None:
        row = self._conn.execute(
            """
            SELECT profile_json FROM profile_snapshots
            WHERE valid = 1
            ORDER BY created_at DESC, id DESC LIMIT 1
            """
        ).fetchone()
        return json.loads(row["profile_json"]) if row else None

    # ── 每日计划 ─────────────────────────────────────────────

    @staticmethod
    def _plan_dict(row) -> dict | None:
        if not row:
            return None
        data = dict(row)
        data["targets"] = json.loads(data.pop("targets_json"))
        return data

    def get_plan(self, plan_date: str) -> dict | None:
        row = self._conn.execute(
            "SELECT * FROM daily_plans WHERE plan_date = ?", (plan_date,)
        ).fetchone()
        return self._plan_dict(row)

    def create_plan(self, plan_date: str, targets: dict, now=None) -> dict:
        now = now or local_now()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO daily_plans
                    (plan_date, targets_json, api_calls, search_count, status, created_at)
                VALUES (?, ?, 0, 0, 'planned', ?)
                ON CONFLICT(plan_date) DO NOTHING
                """,
                (plan_date, json.dumps(targets, ensure_ascii=False), to_db(now)),
            )
        return self.get_plan(plan_date)

    def update_plan_targets(self, plan_date: str, targets: dict) -> None:
        with self._conn:
            self._conn.execute(
                "UPDATE daily_plans SET targets_json = ? WHERE plan_date = ?",
                (json.dumps(targets, ensure_ascii=False), plan_date),
            )

    def set_plan_status(self, plan_date: str, status: str) -> None:
        with self._conn:
            self._conn.execute(
                "UPDATE daily_plans SET status = ? WHERE plan_date = ?",
                (status, plan_date),
            )

    def consume_api_call(self, plan_date: str, daily_limit: int) -> bool:
        with self._conn:
            cursor = self._conn.execute(
                """
                UPDATE daily_plans
                SET api_calls = api_calls + 1
                WHERE plan_date = ? AND api_calls < ?
                """,
                (plan_date, daily_limit),
            )
        return cursor.rowcount > 0

    def get_api_calls(self, plan_date: str) -> int:
        row = self._conn.execute(
            "SELECT api_calls FROM daily_plans WHERE plan_date = ?", (plan_date,)
        ).fetchone()
        return int(row["api_calls"]) if row else 0

    def _ensure_plan_row(self, plan_date: str) -> None:
        with self._conn:
            self._conn.execute(
                """
                INSERT OR IGNORE INTO daily_plans
                    (plan_date, targets_json, api_calls, search_count,
                     status, created_at)
                VALUES (?, '{}', 0, 0, 'planned', ?)
                """,
                (plan_date, to_db(local_now())),
            )

    def consume_call(
        self,
        plan_date: str,
        session_id: int | None,
        daily_limit: int,
        session_limit: int,
    ) -> bool:
        """原子检查并增加每日与单会话 API 调用计数"""
        if self.get_plan(plan_date) is None:
            self._ensure_plan_row(plan_date)
        with self._conn:
            plan = self._conn.execute(
                "SELECT api_calls FROM daily_plans WHERE plan_date = ?",
                (plan_date,),
            ).fetchone()
            if plan is None or int(plan["api_calls"]) >= int(daily_limit):
                return False
            if session_id is not None:
                session = self._conn.execute(
                    "SELECT api_calls FROM sessions WHERE id = ?",
                    (int(session_id),),
                ).fetchone()
                if session is None or int(session["api_calls"]) >= int(session_limit):
                    return False
                self._conn.execute(
                    "UPDATE sessions SET api_calls = api_calls + 1 WHERE id = ?",
                    (int(session_id),),
                )
            self._conn.execute(
                "UPDATE daily_plans SET api_calls = api_calls + 1 WHERE plan_date = ?",
                (plan_date,),
            )
        return True

    def consume_search_call(self, plan_date: str, max_searches: int) -> bool:
        if self.get_plan(plan_date) is None:
            self._ensure_plan_row(plan_date)
        with self._conn:
            cursor = self._conn.execute(
                """
                UPDATE daily_plans
                SET search_count = search_count + 1
                WHERE plan_date = ? AND search_count < ?
                """,
                (plan_date, max_searches),
            )
        return cursor.rowcount > 0

    def get_search_count(self, plan_date: str) -> int:
        row = self._conn.execute(
            "SELECT search_count FROM daily_plans WHERE plan_date = ?",
            (plan_date,),
        ).fetchone()
        return int(row["search_count"]) if row else 0

    # ── 会话与浏览记录 ───────────────────────────────────────

    def create_session(
        self,
        session_date: str,
        planned_start: datetime,
        planned_end: datetime,
        target_duration: int,
        max_items: int,
        now=None,
        status: str = "planned",
    ) -> dict:
        now = now or local_now()
        with self._conn:
            cursor = self._conn.execute(
                """
                INSERT INTO sessions
                    (session_date, planned_start, planned_end, target_duration,
                     max_items, status, started_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_date,
                    to_db(planned_start),
                    to_db(planned_end),
                    int(target_duration),
                    int(max_items),
                    status,
                    to_db(now) if status == "running" else None,
                    to_db(now),
                ),
            )
            session_id = cursor.lastrowid
        return self.get_session(session_id)

    def get_session(self, session_id: int) -> dict | None:
        row = self._conn.execute(
            "SELECT * FROM sessions WHERE id = ?", (int(session_id),)
        ).fetchone()
        return dict(row) if row else None

    def list_sessions(self, session_date: str) -> list[dict]:
        rows = self._conn.execute(
            """
            SELECT * FROM sessions WHERE session_date = ?
            ORDER BY planned_start, id
            """,
            (session_date,),
        ).fetchall()
        return [dict(row) for row in rows]

    def mark_session_running(self, session_id: int, now=None) -> dict | None:
        now = now or local_now()
        with self._conn:
            self._conn.execute(
                """
                UPDATE sessions
                SET status = 'running',
                    started_at = COALESCE(started_at, ?)
                WHERE id = ? AND status IN ('planned', 'running')
                """,
                (to_db(now), int(session_id)),
            )
        return self.get_session(session_id)

    def finish_session(
        self,
        session_id: int,
        status: str,
        now=None,
        reason: str | None = None,
        only_if_running: bool = False,
    ) -> bool:
        now = now or local_now()
        sql = """
            UPDATE sessions
            SET status = ?, ended_at = ?, end_reason = ?
            WHERE id = ?
        """
        params: list = [status, to_db(now), reason, int(session_id)]
        if only_if_running:
            sql += " AND status = 'running'"
        with self._conn:
            cursor = self._conn.execute(sql, params)
        return cursor.rowcount > 0

    def mark_session_missed(self, session_id: int, now=None, reason: str = "missed") -> bool:
        now = now or local_now()
        with self._conn:
            cursor = self._conn.execute(
                """
                UPDATE sessions
                SET status = 'missed', ended_at = ?, end_reason = ?
                WHERE id = ? AND status IN ('planned', 'running')
                """,
                (to_db(now), reason, int(session_id)),
            )
        return cursor.rowcount > 0

    def mark_missed_sessions(self, now=None, grace_minutes: int = 15) -> int:
        now = now or local_now()
        cutoff = now - timedelta(minutes=grace_minutes)
        with self._conn:
            cursor = self._conn.execute(
                """
                UPDATE sessions
                SET status = 'missed', ended_at = ?, end_reason = 'overdue'
                WHERE status = 'planned' AND planned_start < ?
                """,
                (to_db(now), to_db(cutoff)),
            )
        return cursor.rowcount

    def mark_stale_running_failed(self, now=None, stale_minutes: int = 30) -> int:
        now = now or local_now()
        cutoff = now - timedelta(minutes=stale_minutes)
        with self._conn:
            cursor = self._conn.execute(
                """
                UPDATE sessions
                SET status = 'failed', ended_at = ?, end_reason = 'stale_running'
                WHERE status = 'running'
                  AND COALESCE(started_at, planned_start) < ?
                """,
                (to_db(now), to_db(cutoff)),
            )
        return cursor.rowcount

    def next_due_session(self, now=None) -> dict | None:
        now = now or local_now()
        row = self._conn.execute(
            """
            SELECT * FROM sessions
            WHERE status = 'planned' AND planned_start <= ?
            ORDER BY planned_start, id LIMIT 1
            """,
            (to_db(now),),
        ).fetchone()
        return dict(row) if row else None

    def next_planned_session(self, after: datetime) -> dict | None:
        row = self._conn.execute(
            """
            SELECT * FROM sessions
            WHERE status = 'planned' AND planned_start >= ?
            ORDER BY planned_start, id LIMIT 1
            """,
            (to_db(after),),
        ).fetchone()
        return dict(row) if row else None

    def consume_session_api_call(self, session_id: int, limit: int) -> bool:
        with self._conn:
            cursor = self._conn.execute(
                """
                UPDATE sessions
                SET api_calls = api_calls + 1
                WHERE id = ? AND api_calls < ?
                """,
                (int(session_id), int(limit)),
            )
        return cursor.rowcount > 0

    def is_first_session_of_day(self, session: dict) -> bool:
        row = self._conn.execute(
            """
            SELECT id FROM sessions
            WHERE session_date = ?
              AND (planned_start < ? OR (planned_start = ? AND id < ?))
            LIMIT 1
            """,
            (
                session["session_date"],
                session["planned_start"],
                session["planned_start"],
                int(session["id"]),
            ),
        ).fetchone()
        return row is None

    def add_session_item(
        self,
        session_id: int,
        browse_order: int,
        item_type: str,
        content_id: str,
        watch_mode: str,
        planned_watch_seconds: int,
        now=None,
        report_status: str = "pending",
    ) -> int | None:
        now = now or local_now()
        with self._conn:
            try:
                cursor = self._conn.execute(
                    """
                    INSERT INTO session_items
                        (session_id, browse_order, item_type, content_id,
                         watch_mode, planned_watch_seconds, report_status,
                         created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        int(session_id),
                        int(browse_order),
                        item_type,
                        str(content_id),
                        watch_mode,
                        int(planned_watch_seconds),
                        report_status,
                        to_db(now),
                    ),
                )
            except sqlite3.IntegrityError:
                return None
        return cursor.lastrowid

    def record_watch_report(
        self,
        session_id: int,
        item_type: str,
        content_id: str,
        progress: int,
        status: str,
    ) -> bool:
        with self._conn:
            cursor = self._conn.execute(
                """
                UPDATE session_items
                SET reported_progress = ?, report_status = ?
                WHERE session_id = ? AND item_type = ? AND content_id = ?
                  AND report_status = 'pending'
                """,
                (
                    int(progress),
                    status,
                    int(session_id),
                    item_type,
                    str(content_id),
                ),
            )
        return cursor.rowcount > 0

    def has_watch_report(self, item_type: str, content_id: str) -> bool:
        row = self._conn.execute(
            """
            SELECT 1 FROM session_items
            WHERE item_type = ? AND content_id = ?
              AND report_status IN ('pending', 'success', 'failed')
            LIMIT 1
            """,
            (item_type, str(content_id)),
        ).fetchone()
        return row is not None

    def count_daily_viewed(self, plan_date: str) -> int:
        row = self._conn.execute(
            """
            SELECT COUNT(*) AS n
            FROM session_items si
            JOIN sessions s ON s.id = si.session_id
            WHERE s.session_date = ?
            """,
            (plan_date,),
        ).fetchone()
        return int(row["n"]) if row else 0

    def get_session_items(self, session_id: int) -> list[dict]:
        rows = self._conn.execute(
            """
            SELECT * FROM session_items WHERE session_id = ?
            ORDER BY browse_order, id
            """,
            (int(session_id),),
        ).fetchall()
        return [dict(row) for row in rows]

    # ── 内容池 ───────────────────────────────────────────────

    @staticmethod
    def _content_dict(row) -> dict | None:
        if not row:
            return None
        data = dict(row)
        data["tags"] = json.loads(data.pop("tags_json") or "[]")
        data["extra"] = json.loads(data.pop("extra_json") or "{}")
        return data

    def get_content(self, item_type: str, content_id: str) -> dict | None:
        row = self._conn.execute(
            """
            SELECT * FROM content_pool
            WHERE item_type = ? AND content_id = ?
            """,
            (item_type, str(content_id)),
        ).fetchone()
        return self._content_dict(row)

    def upsert_content(self, item: dict, now=None) -> int:
        now = now or local_now()
        item_type = item.get("item_type") or item.get("type") or "video"
        content_id = str(item.get("content_id") or "")
        tags = item.get("tags") or []
        if isinstance(tags, str):
            tags = [tag.strip() for tag in tags.split(",") if tag.strip()]
        extra = item.get("extra") or {}
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO content_pool
                    (item_type, content_id, bvid, aid, cid, dynamic_id, title,
                     description, author_uid, author_name, tid, tags_json,
                     duration, published_at, source, score, match_score,
                     status, first_seen, extra_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                        ?, ?, ?)
                ON CONFLICT(item_type, content_id) DO UPDATE SET
                    bvid = excluded.bvid,
                    aid = excluded.aid,
                    cid = excluded.cid,
                    dynamic_id = excluded.dynamic_id,
                    title = excluded.title,
                    description = excluded.description,
                    author_uid = excluded.author_uid,
                    author_name = excluded.author_name,
                    tid = excluded.tid,
                    tags_json = excluded.tags_json,
                    duration = excluded.duration,
                    published_at = excluded.published_at,
                    source = excluded.source,
                    score = excluded.score,
                    match_score = excluded.match_score,
                    extra_json = excluded.extra_json
                WHERE content_pool.status = 'available'
                """,
                (
                    item_type,
                    content_id,
                    str(item.get("bvid") or ""),
                    str(item.get("aid") or ""),
                    str(item.get("cid") or ""),
                    str(item.get("dynamic_id") or ""),
                    str(item.get("title") or ""),
                    str(item.get("description") or ""),
                    str(item.get("author_uid") or ""),
                    str(item.get("author_name") or ""),
                    int(item.get("tid") or 0),
                    json.dumps(list(tags), ensure_ascii=False),
                    int(item.get("duration") or 0),
                    str(item.get("published_at") or ""),
                    str(item.get("source") or ""),
                    float(item.get("score") or 0),
                    float(item.get("match_score") or 0),
                    str(item.get("status") or "available"),
                    to_db(now),
                    json.dumps(extra, ensure_ascii=False),
                ),
            )
        row = self._conn.execute(
            """
            SELECT id FROM content_pool WHERE item_type = ? AND content_id = ?
            """,
            (item_type, content_id),
        ).fetchone()
        return int(row["id"])

    def get_available_content(self, item_type: str | None = None) -> list[dict]:
        if item_type:
            rows = self._conn.execute(
                """
                SELECT * FROM content_pool
                WHERE status = 'available' AND item_type = ?
                ORDER BY score DESC, id
                """,
                (item_type,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT * FROM content_pool
                WHERE status = 'available'
                ORDER BY score DESC, id
                """
            ).fetchall()
        return [self._content_dict(row) for row in rows]

    def count_available(self, item_type: str | None = None) -> int:
        if item_type:
            row = self._conn.execute(
                """
                SELECT COUNT(*) AS n FROM content_pool
                WHERE status = 'available' AND item_type = ?
                """,
                (item_type,),
            ).fetchone()
        else:
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM content_pool WHERE status = 'available'"
            ).fetchone()
        return int(row["n"]) if row else 0

    def mark_content_consumed(
        self, item_type: str, content_id: str, now=None
    ) -> None:
        now = now or local_now()
        with self._conn:
            self._conn.execute(
                """
                UPDATE content_pool
                SET status = 'consumed', consumed_at = ?
                WHERE item_type = ? AND content_id = ? AND status = 'available'
                """,
                (to_db(now), item_type, str(content_id)),
            )

    def recently_consumed_keys(self, now=None, days: int = 30) -> set[tuple[str, str]]:
        now = now or local_now()
        cutoff = to_db(now - timedelta(days=days))
        rows = self._conn.execute(
            """
            SELECT item_type, content_id FROM content_pool
            WHERE consumed_at IS NOT NULL AND consumed_at >= ?
            """,
            (cutoff,),
        ).fetchall()
        return {(row["item_type"], row["content_id"]) for row in rows}

    def prune_content(self, now=None, limit: int = CONTENT_POOL_LIMIT) -> int:
        now = now or local_now()
        cutoff = to_db(now - timedelta(days=CONTENT_RETENTION_DAYS))
        deleted = 0
        with self._conn:
            cursor = self._conn.execute(
                """
                DELETE FROM content_pool
                WHERE status = 'consumed'
                  AND consumed_at IS NOT NULL
                  AND consumed_at < ?
                """,
                (cutoff,),
            )
            deleted += cursor.rowcount
            count_row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM content_pool"
            ).fetchone()
            excess = int(count_row["n"]) - int(limit)
            if excess > 0:
                cursor = self._conn.execute(
                    """
                    DELETE FROM content_pool
                    WHERE id IN (
                        SELECT id FROM content_pool
                        ORDER BY
                            CASE WHEN status = 'consumed' THEN 0 ELSE 1 END,
                            CASE WHEN consumed_at IS NOT NULL
                                 THEN consumed_at ELSE first_seen END ASC,
                            score ASC,
                            id ASC
                        LIMIT ?
                    )
                    """,
                    (excess,),
                )
                deleted += cursor.rowcount
        return deleted

    # ── 动作幂等与配额 ───────────────────────────────────────

    def reserve_action(
        self,
        session_id: int | None,
        target_type: str,
        target_id: str,
        action: str,
        amount: int = 1,
        now=None,
        comment_text: str = "",
    ) -> int | None:
        now = now or local_now()
        stamp = to_db(now)
        try:
            with self._conn:
                cursor = self._conn.execute(
                    """
                    INSERT INTO action_log
                        (session_id, target_type, target_id, action, amount,
                         status, error, comment_text, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, 'pending', NULL, ?, ?, ?)
                    """,
                    (
                        int(session_id) if session_id is not None else None,
                        target_type,
                        str(target_id),
                        action,
                        int(amount),
                        comment_text,
                        stamp,
                        stamp,
                    ),
                )
        except sqlite3.IntegrityError:
            return None
        return int(cursor.lastrowid)

    def update_action(
        self,
        action_id: int,
        status: str,
        error: str | None = None,
        now=None,
    ) -> None:
        now = now or local_now()
        with self._conn:
            self._conn.execute(
                """
                UPDATE action_log
                SET status = ?, error = ?, updated_at = ?
                WHERE id = ?
                """,
                (status, error, to_db(now), int(action_id)),
            )

    def action_exists(self, target_type: str, target_id: str, action: str) -> bool:
        row = self._conn.execute(
            """
            SELECT 1 FROM action_log
            WHERE target_type = ? AND target_id = ? AND action = ?
            LIMIT 1
            """,
            (target_type, str(target_id), action),
        ).fetchone()
        return row is not None

    def count_daily_action(self, plan_date: str, action: str) -> int:
        if action == "coin":
            row = self._conn.execute(
                """
                SELECT COALESCE(SUM(amount), 0) AS n
                FROM action_log
                WHERE substr(created_at, 1, 10) = ?
                  AND action = ?
                  AND status IN ('pending', 'success', 'unknown')
                """,
                (plan_date, action),
            ).fetchone()
        else:
            row = self._conn.execute(
                """
                SELECT COUNT(*) AS n
                FROM action_log
                WHERE substr(created_at, 1, 10) = ?
                  AND action = ?
                  AND status IN ('pending', 'success', 'unknown')
                """,
                (plan_date, action),
            ).fetchone()
        return int(row["n"]) if row else 0

    def get_recent_actions(self, limit: int = 20) -> list[dict]:
        rows = self._conn.execute(
            """
            SELECT * FROM action_log
            ORDER BY created_at DESC, id DESC LIMIT ?
            """,
            (int(limit),),
        ).fetchall()
        return [dict(row) for row in rows]

    def get_recent_comment_texts(self, now=None, days: int = 7) -> set[str]:
        now = now or local_now()
        cutoff = to_db(now - timedelta(days=days))
        rows = self._conn.execute(
            """
            SELECT DISTINCT comment_text FROM action_log
            WHERE action = 'comment' AND comment_text != ''
              AND created_at >= ?
            """,
            (cutoff,),
        ).fetchall()
        return {row["comment_text"] for row in rows}

    def get_comment_template_usage(self, now=None, days: int = 30) -> dict[str, int]:
        now = now or local_now()
        cutoff = to_db(now - timedelta(days=days))
        rows = self._conn.execute(
            """
            SELECT comment_text, COUNT(*) AS n FROM action_log
            WHERE action = 'comment' AND comment_text != ''
              AND created_at >= ?
            GROUP BY comment_text
            """,
            (cutoff,),
        ).fetchall()
        return {row["comment_text"]: int(row["n"]) for row in rows}

    # ── 熔断 ────────────────────────────────────────────────

    def add_breaker(
        self,
        breaker_type: str,
        reason: str,
        active_at=None,
        resume_at=None,
    ) -> int:
        active_at = active_at or local_now()
        with self._conn:
            cursor = self._conn.execute(
                """
                INSERT INTO circuit_breaker
                    (breaker_type, reason, active_at, resume_at, cleared_at)
                VALUES (?, ?, ?, ?, NULL)
                """,
                (
                    breaker_type,
                    reason[:200],
                    to_db(active_at),
                    to_db(resume_at) if resume_at is not None else None,
                ),
            )
        return int(cursor.lastrowid)

    def active_breakers(self, now=None) -> list[dict]:
        now = now or local_now()
        row_time = to_db(now)
        rows = self._conn.execute(
            """
            SELECT * FROM circuit_breaker
            WHERE cleared_at IS NULL
              AND (resume_at IS NULL OR resume_at > ?)
            ORDER BY id DESC
            """,
            (row_time,),
        ).fetchall()
        return [dict(row) for row in rows]

    def has_active_auth_breaker(self, now=None) -> bool:
        now = now or local_now()
        return any(
            row["breaker_type"] == "auth"
            for row in self.active_breakers(now)
        )

    def clear_breakers(self, breaker_type: str, now=None) -> None:
        now = now or local_now()
        with self._conn:
            self._conn.execute(
                """
                UPDATE circuit_breaker
                SET cleared_at = ?
                WHERE breaker_type = ? AND cleared_at IS NULL
                """,
                (to_db(now), breaker_type),
            )

    def cleanup_session_details(self, now=None, days: int = SESSION_DETAIL_RETENTION_DAYS) -> int:
        now = now or local_now()
        cutoff = to_db(now - timedelta(days=days))
        with self._conn:
            cursor = self._conn.execute(
                """
                DELETE FROM session_items
                WHERE session_id IN (
                    SELECT id FROM sessions WHERE planned_start < ?
                )
                """,
                (cutoff,),
            )
        return cursor.rowcount

    def cleanup(self, now=None) -> dict[str, int]:
        now = now or local_now()
        content_deleted = self.prune_content(now)
        session_items_deleted = self.cleanup_session_details(now)
        return {
            "content_deleted": content_deleted,
            "session_items_deleted": session_items_deleted,
        }
