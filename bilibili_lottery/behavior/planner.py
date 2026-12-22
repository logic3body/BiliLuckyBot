"""每日目标与会话时间表生成"""

import random
from datetime import datetime, timedelta

from .settings import (
    ACTIVE_END_MINUTES,
    ACTIVE_START_MINUTES,
    BLACKOUT_MINUTES,
    FIXED_TASK_MINUTES,
    MIN_SESSION_GAP_MINUTES,
    SEGMENT_WEIGHTS,
    SESSION_COUNT_CHOICES,
    SESSION_GRACE_MINUTES,
    SESSION_MAX_MINUTES,
    SESSION_MIN_MINUTES,
    STALE_RUNNING_MINUTES,
    TARGET_RANGES,
    action_effective_limit,
)
from .timeutil import date_str, local_now


class BehaviorPlanner:
    """负责本地计划生成、恢复与过期处理，不发起外部请求"""

    def __init__(self, repo, settings, rng=None, clock=None):
        self.repo = repo
        self.settings = settings
        self.rng = rng or random.Random()
        self.clock = clock

    def _now(self, now=None) -> datetime:
        if now is not None:
            return now
        return local_now(self.clock)

    def sample_targets(self, cold_start: bool = False) -> dict[str, int]:
        targets = {}
        for key, (low, high) in TARGET_RANGES.items():
            if key == "repost":
                sampled = self.settings.repost_daily
            else:
                sampled = self.rng.randint(low, high)
            limit = action_effective_limit(key, self.settings, cold_start)
            targets[key] = max(0, min(sampled, limit))
        return targets

    def _valid_start(self, day_start: datetime, start: datetime, duration: int, starts) -> bool:
        start_minute = int((start - day_start).total_seconds() // 60)
        end_minute = start_minute + duration / 60.0
        if start_minute < ACTIVE_START_MINUTES:
            return False
        if end_minute > ACTIVE_END_MINUTES:
            return False
        if any(abs(start_minute - fixed) < BLACKOUT_MINUTES for fixed in FIXED_TASK_MINUTES):
            return False
        for existing in starts:
            diff = abs((start - existing).total_seconds())
            if diff < MIN_SESSION_GAP_MINUTES * 60:
                return False
        return True

    def _sample_schedule(self, plan_date: str, now: datetime, count: int):
        day_start = datetime.strptime(plan_date, "%Y-%m-%d")
        fixed_segments = SEGMENT_WEIGHTS
        segments = [(start, end) for start, end, _ in fixed_segments]
        weights = [weight for _, _, weight in fixed_segments]
        durations = [
            self.rng.randint(SESSION_MIN_MINUTES * 60, SESSION_MAX_MINUTES * 60)
            for _ in range(count)
        ]
        starts: list[datetime] = []
        for index in range(count):
            duration = durations[index]
            chosen = None
            for _ in range(2000):
                start_min, end_min = self.rng.choices(segments, weights=weights, k=1)[0]
                minute = self.rng.randint(start_min, max(start_min, end_min - 1))
                candidate = day_start + timedelta(minutes=minute)
                if candidate >= now or plan_date != date_str(now):
                    if self._valid_start(day_start, candidate, duration, starts):
                        chosen = candidate
                        break
                elif self._valid_start(day_start, candidate, duration, starts):
                    chosen = candidate
                    break
            if chosen is None:
                candidates = [
                    day_start + timedelta(minutes=minute)
                    for minute in range(ACTIVE_START_MINUTES, ACTIVE_END_MINUTES)
                    if self._valid_start(
                        day_start,
                        day_start + timedelta(minutes=minute),
                        duration,
                        starts,
                    )
                ]
                if not candidates:
                    raise RuntimeError("无法生成合法会话时间")
                chosen = self.rng.choice(candidates)
            starts.append(chosen)
        paired = sorted(zip(starts, durations), key=lambda pair: pair[0])
        return paired

    def ensure_daily_plan(
        self,
        plan_date: str | None = None,
        now: datetime | None = None,
        cold_start: bool = False,
    ):
        now = self._now(now)
        plan_date = plan_date or date_str(now)
        existing = self.repo.get_plan(plan_date)
        if existing is not None:
            return existing, self.repo.list_sessions(plan_date)

        targets = self.sample_targets(cold_start=cold_start)
        plan = self.repo.create_plan(plan_date, targets, now)
        sessions = self.repo.list_sessions(plan_date)
        if sessions:
            return plan, sessions

        count = self.rng.choice(SESSION_COUNT_CHOICES)
        paired = self._sample_schedule(plan_date, now, count)
        base_items, extra_items = divmod(int(targets["view"]), len(paired))
        for index, (start, duration) in enumerate(paired):
            max_items = base_items + (1 if index < extra_items else 0)
            self.repo.create_session(
                session_date=plan_date,
                planned_start=start,
                planned_end=start + timedelta(seconds=duration),
                target_duration=duration,
                max_items=max_items,
                now=now,
            )
        return plan, self.repo.list_sessions(plan_date)

    def create_immediate_session(
        self,
        count: int | None = None,
        now: datetime | None = None,
    ):
        now = self._now(now)
        plan_date = date_str(now)
        plan, _ = self.ensure_daily_plan(plan_date, now)
        viewed = self.repo.count_daily_viewed(plan_date)
        remaining = max(0, int(plan["targets"].get("view", 0)) - viewed)
        max_items = remaining if count is None else max(0, min(int(count), remaining))
        duration = self.rng.randint(
            SESSION_MIN_MINUTES * 60, SESSION_MAX_MINUTES * 60
        )
        session = self.repo.create_session(
            session_date=plan_date,
            planned_start=now,
            planned_end=now + timedelta(seconds=duration),
            target_duration=duration,
            max_items=max_items,
            now=now,
        )
        return plan, session

    def recover_stale(self, now: datetime | None = None) -> dict:
        now = self._now(now)
        stale = self.repo.mark_stale_running_failed(now, STALE_RUNNING_MINUTES)
        missed = self.repo.mark_missed_sessions(now, SESSION_GRACE_MINUTES)
        cleanup = self.repo.cleanup(now)
        return {
            "stale_running": stale,
            "missed": missed,
            **cleanup,
        }

    def next_planned_session(self, now: datetime | None = None) -> dict | None:
        now = self._now(now)
        return self.repo.next_planned_session(now)
