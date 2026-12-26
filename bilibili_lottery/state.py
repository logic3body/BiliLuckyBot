"""抽奖参与状态存储（SQLite，支持失败重试与并发安全）"""

import json
import pathlib
import sqlite3
from datetime import datetime, timedelta

from .paths import CRAWLED_IDS_FILE, PARTICIPATED_FILE, STATE_DB_FILE
from .redact import sanitize_text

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

CURSOR_SCHEMA = """
CREATE TABLE IF NOT EXISTS source_cursors (
    source_key TEXT PRIMARY KEY,
    cursor TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""

DISCOVERED_SCHEMA = """
CREATE TABLE IF NOT EXISTS discovered_sources (
    uid TEXT PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    hit_count INTEGER NOT NULL DEFAULT 0,
    flat INTEGER NOT NULL DEFAULT 0,
    sample_url TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'candidate',
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL
)
"""

DISCOVERED_EVENTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS discovered_source_events (
    uid TEXT NOT NULL,
    event_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (uid, event_id)
)
"""

PARTICIPATION_ACTIONS_SCHEMA = """
CREATE TABLE IF NOT EXISTS participation_actions (
    dyn_id TEXT NOT NULL,
    action TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'success',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (dyn_id, action)
)
"""

CRAWLED_IDS_SCHEMA = """
CREATE TABLE IF NOT EXISTS crawled_dynamic_ids (
    dyn_id TEXT PRIMARY KEY,
    crawled_at TEXT NOT NULL
)
"""

SOURCE_DYNAMICS_SCHEMA = """
CREATE TABLE IF NOT EXISTS source_dynamics (
    dyn_id TEXT PRIMARY KEY,
    source_uid TEXT NOT NULL DEFAULT '',
    fetched_at TEXT NOT NULL,
    processed_at TEXT
)
"""

CANDIDATE_DYNAMICS_SCHEMA = """
CREATE TABLE IF NOT EXISTS candidate_dynamics (
    dyn_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL DEFAULT 'forward',
    author_uid TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    origin_dyn_id TEXT NOT NULL DEFAULT '',
    source_uid TEXT NOT NULL DEFAULT '',
    fetched_at TEXT NOT NULL,
    processed_at TEXT
)
"""

DISCOVERED_STATUS_CANDIDATE = "candidate"
DISCOVERED_STATUS_ENABLED = "enabled"
DISCOVERED_STATUS_IGNORED = "ignored"
DISCOVERED_STATUSES = {
    DISCOVERED_STATUS_CANDIDATE,
    DISCOVERED_STATUS_ENABLED,
    DISCOVERED_STATUS_IGNORED,
}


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
        self._conn.execute(CURSOR_SCHEMA)
        self._conn.execute(DISCOVERED_SCHEMA)
        self._conn.execute(DISCOVERED_EVENTS_SCHEMA)
        self._conn.execute(PARTICIPATION_ACTIONS_SCHEMA)
        self._conn.execute(CRAWLED_IDS_SCHEMA)
        self._conn.execute(SOURCE_DYNAMICS_SCHEMA)
        self._conn.execute(CANDIDATE_DYNAMICS_SCHEMA)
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
                sanitize_text(error, limit=300),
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
                sanitize_text(reason, limit=300) or None,
                now,
                now,
            ),
        )
        self._conn.commit()

    def get_completed_actions(self, dyn_id: str) -> set[str]:
        """获取指定动态已成功完成的动作集合，用于失败重试时避免重复执行"""
        rows = self._conn.execute(
            """
            SELECT action FROM participation_actions
            WHERE dyn_id = ? AND status = 'success'
            """,
            (str(dyn_id),),
        ).fetchall()
        return {row["action"] for row in rows}

    def mark_action_completed(self, dyn_id: str, action: str):
        """记录指定动态的单个动作已成功完成"""
        now = _now()
        self._conn.execute(
            """
            INSERT INTO participation_actions
                (dyn_id, action, status, updated_at)
            VALUES (?, ?, 'success', ?)
            ON CONFLICT(dyn_id, action) DO UPDATE SET
                status = excluded.status,
                updated_at = excluded.updated_at
            """,
            (str(dyn_id), str(action), now),
        )
        self._conn.commit()

    def get_cursor(self, source_key: str) -> str | None:
        """获取指定来源上次成功抓取的最新动态 ID 水位"""
        row = self._conn.execute(
            "SELECT cursor FROM source_cursors WHERE source_key = ?",
            (str(source_key),),
        ).fetchone()
        return row["cursor"] if row else None

    def set_cursor(self, source_key: str, cursor: str):
        """保存指定来源的最新动态 ID 水位"""
        now = _now()
        self._conn.execute(
            """
            INSERT INTO source_cursors (source_key, cursor, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(source_key) DO UPDATE SET
                cursor = excluded.cursor,
                updated_at = excluded.updated_at
            """,
            (str(source_key), str(cursor), now),
        )
        self._conn.commit()

    def record_discovered_source(
        self,
        uid,
        name: str = "",
        source: str = "",
        event_id: str = "",
        sample_url: str = "",
        flat: bool | None = None,
    ) -> bool:
        """记录一次候选来源命中，同一事件幂等，返回是否新增命中"""
        uid = str(uid)
        if not uid:
            return False
        now = _now()
        if event_id:
            cursor = self._conn.execute(
                """
                INSERT OR IGNORE INTO discovered_source_events
                    (uid, event_id, created_at)
                VALUES (?, ?, ?)
                """,
                (uid, str(event_id), now),
            )
            if cursor.rowcount == 0:
                return False

        row = self._conn.execute(
            "SELECT flat FROM discovered_sources WHERE uid = ?",
            (uid,),
        ).fetchone()
        if row is None:
            self._conn.execute(
                """
                INSERT INTO discovered_sources
                    (uid, name, source, hit_count, flat, sample_url,
                     status, first_seen, last_seen)
                VALUES (?, ?, ?, 1, ?, ?, ?, ?, ?)
                """,
                (
                    uid,
                    name,
                    source,
                    1 if flat else 0,
                    sample_url,
                    DISCOVERED_STATUS_CANDIDATE,
                    now,
                    now,
                ),
            )
        else:
            flat_value = row["flat"] if flat is None else int(bool(flat))
            self._conn.execute(
                """
                UPDATE discovered_sources SET
                    name = CASE WHEN ? != '' THEN ? ELSE name END,
                    source = CASE WHEN ? != '' THEN ? ELSE source END,
                    hit_count = hit_count + 1,
                    flat = ?,
                    sample_url = CASE
                        WHEN sample_url = '' AND ? != '' THEN ?
                        ELSE sample_url
                    END,
                    last_seen = ?
                WHERE uid = ?
                """,
                (
                    name,
                    name,
                    source,
                    source,
                    flat_value,
                    sample_url,
                    sample_url,
                    now,
                    uid,
                ),
            )
        self._conn.commit()
        return True

    def list_discovered_sources(
        self,
        status: str | None = None,
        limit: int = 100,
    ) -> list[dict]:
        """列出候选来源，按命中次数和最近发现时间排序"""
        sql = "SELECT * FROM discovered_sources"
        params: list = []
        if status:
            sql += " WHERE status = ?"
            params.append(status)
        sql += " ORDER BY hit_count DESC, last_seen DESC LIMIT ?"
        params.append(int(limit))
        rows = self._conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def set_discovered_source_status(
        self,
        uid,
        status: str,
        flat: bool | None = None,
    ) -> bool:
        """更新候选来源状态，返回是否找到该来源"""
        if status not in DISCOVERED_STATUSES:
            raise ValueError(f"未知来源状态: {status}")
        sql = "UPDATE discovered_sources SET status = ?"
        params: list = [status]
        if flat is not None:
            sql += ", flat = ?"
            params.append(int(bool(flat)))
        sql += " WHERE uid = ?"
        params.append(str(uid))
        cursor = self._conn.execute(sql, params)
        self._conn.commit()
        return cursor.rowcount > 0

    def enabled_discovered_sources(self) -> list[tuple[int, bool]]:
        """返回已启用的自动发现来源 (uid, flat)"""
        rows = self._conn.execute(
            """
            SELECT uid, flat FROM discovered_sources
            WHERE status = ?
            ORDER BY uid
            """,
            (DISCOVERED_STATUS_ENABLED,),
        ).fetchall()
        result = []
        for row in rows:
            try:
                uid = int(row["uid"])
            except (TypeError, ValueError):
                continue
            result.append((uid, bool(row["flat"])))
        return result

    def cleanup(self, retention_days: int = 30) -> dict:
        """删除已处理完成且超过保留期的来源/候选动态记录"""
        cutoff = (
            datetime.now() - timedelta(days=int(retention_days))
        ).isoformat(timespec="seconds")
        source_deleted = self._conn.execute(
            """
            DELETE FROM source_dynamics
            WHERE processed_at IS NOT NULL AND processed_at < ?
            """,
            (cutoff,),
        ).rowcount
        candidate_deleted = self._conn.execute(
            """
            DELETE FROM candidate_dynamics
            WHERE processed_at IS NOT NULL AND processed_at < ?
            """,
            (cutoff,),
        ).rowcount
        self._conn.commit()
        return {
            "source_deleted": source_deleted,
            "candidate_deleted": candidate_deleted,
        }

    def stats(self, recent_failures: int = 5) -> dict:
        """汇总参与状态、来源和最近失败记录，供 status 命令展示"""
        participation = {
            row["status"]: row["count"]
            for row in self._conn.execute(
                "SELECT status, COUNT(*) AS count FROM participations GROUP BY status"
            )
        }
        pending_failed = self._conn.execute(
            """
            SELECT COUNT(*) AS count FROM participations
            WHERE status = ? AND attempts < ?
            """,
            (STATUS_FAILED, self.max_attempts),
        ).fetchone()["count"]
        exhausted_failed = self._conn.execute(
            """
            SELECT COUNT(*) AS count FROM participations
            WHERE status = ? AND attempts >= ?
            """,
            (STATUS_FAILED, self.max_attempts),
        ).fetchone()["count"]
        discovered = {
            row["status"]: row["count"]
            for row in self._conn.execute(
                "SELECT status, COUNT(*) AS count FROM discovered_sources GROUP BY status"
            )
        }
        cursors = self._conn.execute(
            "SELECT COUNT(*) AS count FROM source_cursors"
        ).fetchone()["count"]
        last_updated = self._conn.execute(
            "SELECT MAX(updated_at) AS value FROM participations"
        ).fetchone()["value"]
        failures = [
            dict(row)
            for row in self._conn.execute(
                """
                SELECT dyn_id, action, attempts, last_error, updated_at
                FROM participations
                WHERE status = ?
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (STATUS_FAILED, int(recent_failures)),
            )
        ]
        return {
            "participated": participation.get(STATUS_PARTICIPATED, 0),
            "skipped": participation.get(STATUS_SKIPPED, 0),
            "failed_pending": pending_failed,
            "failed_exhausted": exhausted_failed,
            "discovered": discovered,
            "cursors": cursors,
            "last_updated": last_updated,
            "recent_failures": failures,
        }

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

    def record_candidates(self, candidates, source_uid="") -> int:
        """记录抽奖候选动态及首次发现时间，同一动态只记录一次"""
        now = _now()
        values = []
        for item in candidates or []:
            if isinstance(item, dict):
                getter = item.get
            else:
                getter = lambda key, default=None, _item=item: getattr(
                    _item, key, default
                )
            dyn_id = getter("dyn_id")
            if not dyn_id:
                continue
            values.append((
                str(dyn_id),
                str(getter("kind") or "forward"),
                str(getter("author_uid") or ""),
                str(getter("name") or ""),
                str(getter("url") or ""),
                str(getter("origin_dyn_id") or ""),
                str(source_uid or ""),
                now,
            ))
        if not values:
            return 0
        before = self._conn.total_changes
        self._conn.executemany(
            """
            INSERT OR IGNORE INTO candidate_dynamics
                (dyn_id, kind, author_uid, name, url, origin_dyn_id,
                 source_uid, fetched_at, processed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL)
            """,
            values,
        )
        self._conn.commit()
        return self._conn.total_changes - before

    def pending_candidates(
        self,
        limit: int | None = None,
        source_uid=None,
    ) -> list[dict]:
        """按发现时间倒序返回待处理的候选动态"""
        sql = "SELECT * FROM candidate_dynamics WHERE processed_at IS NULL"
        params: list = []
        if source_uid is not None:
            sql += " AND source_uid = ?"
            params.append(str(source_uid))
        sql += " ORDER BY CAST(dyn_id AS INTEGER) DESC, fetched_at DESC"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))
        rows = self._conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def mark_candidates_processed(self, dyn_ids) -> int:
        """标记候选动态已处理完成，返回更新条数"""
        now = _now()
        values = [(now, str(dyn_id)) for dyn_id in dyn_ids if dyn_id]
        if not values:
            return 0
        before = self._conn.total_changes
        self._conn.executemany(
            """
            UPDATE candidate_dynamics SET processed_at = ?
            WHERE dyn_id = ? AND processed_at IS NULL
            """,
            values,
        )
        self._conn.commit()
        return self._conn.total_changes - before

    def expire_pending_candidates(self, max_age_hours: float) -> int:
        """将超过最大时效仍未处理的候选标记为过期，返回条数"""
        cutoff = (
            datetime.now() - timedelta(hours=float(max_age_hours))
        ).isoformat(timespec="seconds")
        now = _now()
        cursor = self._conn.execute(
            """
            UPDATE candidate_dynamics SET processed_at = ?
            WHERE processed_at IS NULL AND fetched_at < ?
            """,
            (now, cutoff),
        )
        self._conn.commit()
        return cursor.rowcount

    def record_source_dynamics(self, source_uid, dyn_ids) -> int:
        """记录抓取到的来源动态及首次抓取时间，返回新增条数"""
        now = _now()
        values = [
            (str(dyn_id), str(source_uid), now)
            for dyn_id in dyn_ids
            if dyn_id
        ]
        if not values:
            return 0
        before = self._conn.total_changes
        self._conn.executemany(
            """
            INSERT OR IGNORE INTO source_dynamics
                (dyn_id, source_uid, fetched_at, processed_at)
            VALUES (?, ?, ?, NULL)
            """,
            values,
        )
        self._conn.commit()
        return self._conn.total_changes - before

    def processed_source_dynamic_ids(self, source_uid) -> set[str]:
        """返回指定来源已处理完成的动态 ID"""
        rows = self._conn.execute(
            """
            SELECT dyn_id FROM source_dynamics
            WHERE source_uid = ? AND processed_at IS NOT NULL
            """,
            (str(source_uid),),
        ).fetchall()
        return {row["dyn_id"] for row in rows}

    def mark_source_dynamics_processed(self, dyn_ids) -> int:
        """标记来源动态已处理完成，返回更新条数"""
        now = _now()
        values = [(now, str(dyn_id)) for dyn_id in dyn_ids if dyn_id]
        if not values:
            return 0
        before = self._conn.total_changes
        self._conn.executemany(
            """
            UPDATE source_dynamics SET processed_at = ?
            WHERE dyn_id = ? AND processed_at IS NULL
            """,
            values,
        )
        self._conn.commit()
        return self._conn.total_changes - before

    def crawled_ids(self) -> set[str]:
        """返回已爬取过的动态 ID 集合"""
        rows = self._conn.execute(
            "SELECT dyn_id FROM crawled_dynamic_ids"
        ).fetchall()
        return {row["dyn_id"] for row in rows}

    def add_crawled_ids(self, ids) -> int:
        """记录已爬取的动态 ID，返回新增条数"""
        now = _now()
        values = [(str(dyn_id), now) for dyn_id in ids if dyn_id]
        if not values:
            return 0
        before = self._conn.total_changes
        self._conn.executemany(
            """
            INSERT OR IGNORE INTO crawled_dynamic_ids (dyn_id, crawled_at)
            VALUES (?, ?)
            """,
            values,
        )
        self._conn.commit()
        return self._conn.total_changes - before

    def import_legacy_crawled_ids(
        self,
        path: pathlib.Path = CRAWLED_IDS_FILE,
    ) -> int:
        """把旧版 crawled_ids.json 导入状态库，返回新增条数"""
        path = pathlib.Path(path)
        if not path.exists():
            return 0
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError):
            return 0
        return self.add_crawled_ids(data.get("ids", []))
