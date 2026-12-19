"""会话外部请求预算、间隔控制与错误熔断"""

import time
from datetime import timedelta

from .errors import (
    ApiLimitExceeded,
    BehaviorError,
    CircuitBroken,
    classify_error,
    sanitize_error,
)
from .settings import (
    API_MIN_INTERVAL_SECONDS,
    DAILY_API_LIMIT,
    SESSION_API_LIMIT,
)
from .timeutil import local_now, next_midnight


class SessionApi:
    """统一控制行为模块的所有外部 API 请求"""

    def __init__(
        self,
        repo,
        plan_date: str,
        session_id: int | None,
        *,
        settings=None,
        clock=None,
        sleep=None,
        monotonic=None,
        dry_run: bool = False,
        daily_limit: int = DAILY_API_LIMIT,
        session_limit: int = SESSION_API_LIMIT,
        min_interval: float = API_MIN_INTERVAL_SECONDS,
    ):
        self.repo = repo
        self.plan_date = plan_date
        self.session_id = session_id
        self.settings = settings
        self.clock = clock
        self.sleep = sleep
        self.monotonic = monotonic or time.monotonic
        self.dry_run = dry_run
        self.daily_limit = daily_limit
        self.session_limit = session_limit
        self.min_interval = min_interval
        self.last_call_at: float | None = None
        self.consecutive_failures = 0
        self.call_count = 0

    def _now(self):
        return local_now(self.clock)

    async def _sleep(self, seconds: float):
        if seconds <= 0:
            return
        if self.sleep is not None:
            result = self.sleep(seconds)
            if hasattr(result, "__await__"):
                await result
        else:
            import asyncio

            await asyncio.sleep(seconds)

    async def _wait_interval(self):
        if self.last_call_at is None or self.min_interval <= 0:
            return
        elapsed = self.monotonic() - self.last_call_at
        remaining = self.min_interval - elapsed
        if remaining > 0:
            await self._sleep(remaining)

    def _trigger(self, kind: str, reason: str) -> CircuitBroken:
        now = self._now()
        if kind == "auth":
            self.repo.add_breaker("auth", reason, active_at=now, resume_at=None)
            return CircuitBroken("auth", reason, cause_kind="auth")
        if kind == "risk":
            self.repo.add_breaker(
                "risk", reason, active_at=now, resume_at=next_midnight(now)
            )
            return CircuitBroken("risk", reason, cause_kind="risk")
        self.repo.add_breaker(
            "general_failures",
            reason,
            active_at=now,
            resume_at=now + timedelta(hours=6),
        )
        return CircuitBroken(
            "general_failures", reason, cause_kind=kind
        )

    async def request(self, label: str, operation, write: bool = False):
        if self.dry_run and write:
            raise BehaviorError("dry-run 模式禁止写请求")
        await self._wait_interval()
        if not self.repo.consume_call(
            self.plan_date,
            self.session_id,
            self.daily_limit,
            self.session_limit,
        ):
            raise ApiLimitExceeded("达到行为模块 API 调用上限")
        self.last_call_at = self.monotonic()
        self.call_count += 1
        try:
            result = await operation()
        except CircuitBroken:
            raise
        except Exception as exc:
            kind = classify_error(exc)
            reason = sanitize_error(exc)
            if kind in ("auth", "risk"):
                raise self._trigger(kind, reason) from exc
            self.consecutive_failures += 1
            if self.consecutive_failures >= 3:
                raise self._trigger(kind, reason) from exc
            raise
        self.consecutive_failures = 0
        return result
