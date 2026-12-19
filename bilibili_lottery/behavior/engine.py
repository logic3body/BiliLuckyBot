"""单次行为会话执行引擎"""

import asyncio
import random
import time
from datetime import timedelta

from .actions import ACTION_ORDER, ActionService
from .content import ContentService
from .context import SessionApi
from .errors import (
    ApiLimitExceeded,
    BehaviorError,
    CircuitBroken,
    classify_error,
    sanitize_error,
)
from .profile import ProfileService
from .settings import effective_targets
from .timeutil import from_db, local_now


class BehaviorEngine:
    """编排画像刷新、内容浏览、进度上报与互动动作"""

    def __init__(
        self,
        repo,
        settings,
        planner,
        client,
        *,
        rng=None,
        clock=None,
        sleep=None,
        monotonic=None,
        recover_credential=None,
    ):
        self.repo = repo
        self.settings = settings
        self.planner = planner
        self.client = client
        self.rng = rng or random.Random()
        self.clock = clock
        self.sleep = sleep
        self.monotonic = monotonic
        self.recover_credential = recover_credential
        if hasattr(client, "max_retries"):
            client.max_retries = 1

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
            await asyncio.sleep(seconds)

    async def _default_recover_credential(self) -> bool:
        try:
            from ..utils import ensure_credential

            credential = await ensure_credential(self.client.credential)
            if credential is not None:
                self.client.credential = credential
            return bool(await self.client.check_cookie_valid())
        except Exception:
            return False

    async def _recover_credential(self) -> bool:
        if self.recover_credential is not None:
            try:
                result = self.recover_credential()
                if hasattr(result, "__await__"):
                    result = await result
                return bool(result)
            except Exception:
                return False
        return await self._default_recover_credential()

    def _plan_watch(self, duration: int) -> tuple[str, int]:
        mode = self.rng.choices(
            ("fast", "partial", "near"),
            weights=(25, 45, 30),
            k=1,
        )[0]
        if mode == "fast":
            seconds = self.rng.randint(5, 15)
        elif mode == "partial":
            seconds = duration * self.rng.uniform(0.15, 0.60)
        else:
            seconds = duration * self.rng.uniform(0.70, 0.95)
        planned = max(1, min(duration, int(round(seconds))))
        return mode, planned

    async def _check_start_breakers(self, session: dict, now) -> tuple[bool, str]:
        active = self.repo.active_breakers(now)
        if not active:
            return True, ""
        auth_active = any(row["breaker_type"] == "auth" for row in active)
        if auth_active and self.repo.is_first_session_of_day(session):
            if await self._recover_credential():
                self.repo.clear_breakers("auth", self._now())
                active = self.repo.active_breakers(self._now())
                if not active:
                    return True, ""
            else:
                return False, "auth"
        if active:
            return False, active[0]["breaker_type"]
        return True, ""

    async def _report_watch(
        self,
        ctx: SessionApi,
        session_id: int,
        item: dict,
        actual_watch: int,
        deadline,
        now,
    ) -> tuple[bool, str]:
        """上报观看进度；返回 (是否继续, 结束原因)"""
        if item.get("item_type") != "video":
            return True, ""
        if not self.settings.watch_history:
            self.repo.record_watch_report(
                session_id, "video", item["content_id"], actual_watch, "disabled"
            )
            return True, ""
        cid_value = item.get("cid")
        cid = int(cid_value) if str(cid_value or "").isdigit() else None

        async def operation():
            return await self.client.report_watch_history(
                item["bvid"], progress=int(actual_watch), cid=cid
            )

        try:
            await ctx.request("上报观看进度失败", operation, write=True)
        except ApiLimitExceeded:
            self.repo.record_watch_report(
                session_id, "video", item["content_id"], actual_watch, "failed"
            )
            return False, "api_limit"
        except CircuitBroken:
            self.repo.record_watch_report(
                session_id, "video", item["content_id"], actual_watch, "failed"
            )
            raise
        except Exception:
            self.repo.record_watch_report(
                session_id, "video", item["content_id"], actual_watch, "failed"
            )
            return True, ""
        self.repo.record_watch_report(
            session_id, "video", item["content_id"], actual_watch, "success"
        )
        return True, ""

    async def run_session(self, session_id: int, dry_run: bool = False) -> dict:
        session = self.repo.get_session(session_id)
        if session is None:
            return {"status": "failed", "reason": "not_found"}
        if session["status"] not in ("planned", "running"):
            return {
                "status": session["status"],
                "reason": session.get("end_reason") or "not_runnable",
            }

        now = self._now()
        session = self.repo.mark_session_running(session_id, now) or session
        if session["status"] not in ("planned", "running"):
            return {
                "status": session["status"],
                "reason": session.get("end_reason") or "not_runnable",
            }
        plan_date = session["session_date"]
        effective_dry_run = bool(dry_run or self.settings.dry_run)

        def finish(status: str, reason: str, extra: dict | None = None):
            self.repo.finish_session(
                session_id,
                status,
                self._now(),
                reason,
                only_if_running=True,
            )
            current = self.repo.get_session(session_id) or {}
            result = {
                "status": current.get("status", status),
                "reason": current.get("end_reason") or reason,
            }
            if extra:
                result.update(extra)
            return result

        ok, breaker_reason = await self._check_start_breakers(session, now)
        if not ok:
            return finish("failed", breaker_reason)

        plan = self.repo.get_plan(plan_date)
        if plan is None:
            plan = self.repo.create_plan(
                plan_date,
                {key: 0 for key in effective_targets({}, self.settings)},
                now,
            )

        started_at = (
            from_db(session["started_at"])
            if session.get("started_at")
            else now
        )
        planned_end = from_db(session["planned_end"])
        duration_seconds = int(session.get("target_duration") or 0)
        deadline = min(
            started_at + timedelta(seconds=duration_seconds),
            planned_end,
        )

        ctx = SessionApi(
            self.repo,
            plan_date,
            session_id,
            settings=self.settings,
            clock=self.clock,
            sleep=self.sleep,
            monotonic=self.monotonic,
            dry_run=effective_dry_run,
        )

        self_uid = str(
            getattr(getattr(self.client, "credential", None), "dedeuserid", "")
            or ""
        )
        profile_service = ProfileService(
            self.repo,
            self.settings,
            self.client,
            ctx.request,
            self_uid=self_uid,
        )
        try:
            profile, refreshed = await profile_service.ensure_profile(
                plan_date, self._now()
            )
        except CircuitBroken as exc:
            return finish("failed", exc.breaker_type)
        except ApiLimitExceeded:
            return finish("completed", "api_limit")
        except Exception as exc:
            print(f"画像刷新失败: {sanitize_error(exc)}")
            return finish("failed", "profile_error")

        targets = effective_targets(
            plan.get("targets", {}),
            self.settings,
            cold_start=bool(profile.get("cold_start")),
        )
        viewed = self.repo.count_daily_viewed(plan_date)
        remaining_view = max(0, int(targets.get("view", 0)) - viewed)
        max_items = min(int(session.get("max_items") or 0), remaining_view)
        if max_items <= 0:
            return finish("completed", "quota")

        content_service = ContentService(
            self.repo,
            self.settings,
            self.client,
            ctx.request,
            profile,
            self.rng,
            self.clock,
        )
        try:
            await content_service.refresh(
                self._now(), required_count=min(max_items, 10)
            )
        except CircuitBroken as exc:
            return finish("failed", exc.breaker_type)
        except ApiLimitExceeded:
            return finish("completed", "api_limit")
        except Exception as exc:
            print(f"内容刷新失败: {sanitize_error(exc)}")
            return finish("failed", "content_error")

        items = content_service.select_items(max_items)
        if effective_dry_run:
            print(
                f"[dry-run] 会话 {session_id}，画像冷启动: "
                f"{bool(profile.get('cold_start'))}，候选 {len(items)} 条"
            )
            for index, item in enumerate(items, 1):
                print(
                    f"  {index}. [{item['item_type']}] {item.get('title', '')[:32]}"
                )
            return finish("completed", "dry_run", {"preview_items": len(items)})
        if not items:
            return finish("completed", "no_content")

        actions = ActionService(
            self.repo,
            self.settings,
            self.client,
            ctx.request,
            profile,
            targets,
            session_id,
            plan_date,
            self.rng,
            self.clock,
        )

        status = "completed"
        reason = "completed"
        action_results: list[dict] = []
        browse_order = 0

        try:
            for index, item in enumerate(items):
                if browse_order >= max_items:
                    reason = "max_items"
                    break
                if self._now() >= deadline:
                    reason = "time_limit"
                    break
                viewed_now = self.repo.count_daily_viewed(plan_date)
                if viewed_now >= int(targets.get("view", 0)):
                    reason = "quota"
                    break

                remaining_time = (deadline - self._now()).total_seconds()
                if int(remaining_time) <= 0:
                    reason = "time_limit"
                    break

                if item.get("item_type") == "video":
                    duration = int(item.get("duration") or 0) or 60
                    mode, planned_watch = self._plan_watch(duration)
                    actual_watch = min(
                        planned_watch, duration, int(remaining_time)
                    )
                    if actual_watch <= 0:
                        reason = "time_limit"
                        break
                    already_reported = self.repo.has_watch_report(
                        "video", item["content_id"]
                    )
                    report_status = "skipped" if already_reported else "pending"
                    added = self.repo.add_session_item(
                        session_id,
                        browse_order,
                        "video",
                        item["content_id"],
                        mode,
                        planned_watch,
                        self._now(),
                        report_status=report_status,
                    )
                    if added is None:
                        continue
                    await self._sleep(actual_watch)
                    self.repo.mark_content_consumed(
                        "video", item["content_id"], self._now()
                    )
                    watch_ratio = min(1.0, actual_watch / duration)
                    watched_seconds = float(actual_watch)
                    if report_status == "pending":
                        keep_going, report_reason = await self._report_watch(
                            ctx,
                            session_id,
                            item,
                            actual_watch,
                            deadline,
                            self._now(),
                        )
                        if not keep_going:
                            status = "completed"
                            reason = report_reason
                            browse_order += 1
                            break
                else:
                    mode = "browse"
                    planned_watch = self.rng.randint(8, 20)
                    actual_watch = min(
                        planned_watch, int((deadline - self._now()).total_seconds())
                    )
                    if actual_watch <= 0:
                        reason = "time_limit"
                        break
                    added = self.repo.add_session_item(
                        session_id,
                        browse_order,
                        "dynamic",
                        item["content_id"],
                        mode,
                        planned_watch,
                        self._now(),
                        report_status="not_applicable",
                    )
                    if added is None:
                        continue
                    await self._sleep(actual_watch)
                    self.repo.mark_content_consumed(
                        "dynamic", item["content_id"], self._now()
                    )
                    watch_ratio = 1.0
                    watched_seconds = float(actual_watch)

                browse_order += 1
                print(
                    f"[会话 {session_id}] 浏览 {index + 1}/{len(items)}: "
                    f"{item.get('title', '')[:32]} ({actual_watch}秒)"
                )

                circuit_exc = None
                for action in ACTION_ORDER:
                    if self._now() >= deadline:
                        reason = "time_limit"
                        break
                    try:
                        result = await actions.maybe_execute(
                            action,
                            session_id,
                            item,
                            watched_seconds,
                            watch_ratio,
                        )
                    except CircuitBroken as exc:
                        circuit_exc = exc
                        break
                    except ApiLimitExceeded:
                        reason = "api_limit"
                        break
                    if result is None:
                        continue
                    action_results.append(result)
                    print(
                        f"  动作 {result['action']}: {result['status']}"
                        + (
                            f" x{result['amount']}"
                            if result.get("amount", 1) > 1
                            else ""
                        )
                    )
                    pause = self.rng.uniform(1, 4)
                    remaining_time = (deadline - self._now()).total_seconds()
                    if remaining_time > 0:
                        await self._sleep(min(pause, remaining_time))
                if circuit_exc is not None:
                    raise circuit_exc
                if reason in ("time_limit", "api_limit"):
                    break

                if index < len(items) - 1 and browse_order < max_items:
                    pause = self.rng.uniform(5, 30)
                    if self.rng.random() < 0.1:
                        pause += self.rng.uniform(25, 60)
                    remaining_time = (deadline - self._now()).total_seconds()
                    if remaining_time <= 0:
                        reason = "time_limit"
                        break
                    await self._sleep(min(pause, remaining_time))
        except CircuitBroken as exc:
            status = "failed"
            reason = exc.breaker_type
            print(f"会话因熔断提前结束: {exc.breaker_type}")
        except ApiLimitExceeded:
            status = "completed"
            reason = "api_limit"
        except BehaviorError as exc:
            status = "failed"
            reason = "error"
            print(f"会话失败: {sanitize_error(exc)}")
        except Exception as exc:
            status = "failed"
            reason = "internal_error"
            kind = classify_error(exc)
            print(f"会话异常({kind}): {sanitize_error(exc)}")

        print(
            f"[会话 {session_id}] 结束: {status} ({reason})，"
            f"浏览 {browse_order} 条，动作 {len(action_results)} 个，"
            f"API {ctx.call_count} 次"
        )
        return finish(
            status,
            reason,
            {
                "viewed": browse_order,
                "actions": action_results,
                "api_calls": ctx.call_count,
                "profile_refreshed": refreshed,
            },
        )
