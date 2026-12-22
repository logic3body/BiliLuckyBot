"""行为写操作的条件判断、幂等预留与失败分类"""

from ..sources import is_lottery_text, is_winning_announcement
from .comments import classify_content, valid_templates
from .errors import ApiLimitExceeded, CircuitBroken, classify_error, sanitize_error
from .profile import parse_favorite_folders
from .timeutil import local_now

ACTION_ORDER = ("like", "coin", "favorite", "comment", "follow", "repost")
HIGH_MATCH = 0.6


def _is_lottery_content(content: dict) -> bool:
    """判断动态是否属于抽奖相关内容，避免行为模拟转发抽奖"""
    text = " ".join(
        str(content.get(key) or "")
        for key in ("title", "description")
    )
    tags = content.get("tags") or []
    if tags:
        text = f"{text} {' '.join(str(tag) for tag in tags)}"
    return is_lottery_text(text) or is_winning_announcement(text)


def choose_comment(repo, rng, content: dict, now) -> str | None:
    """按内容分类选择近期未使用且 30 天内最少使用的模板"""
    category = classify_content(
        content.get("tid") or 0,
        content.get("tags") or [],
        content.get("title") or "",
    )
    templates = valid_templates(category)
    recent = repo.get_recent_comment_texts(now, days=7)
    available = [text for text in templates if text not in recent]
    if not available:
        all_templates = []
        for category_name in (
            "general", "tech", "game", "anime", "music", "food", "life", "funny"
        ):
            all_templates.extend(valid_templates(category_name))
        available = [
            text for text in dict.fromkeys(all_templates) if text not in recent
        ]
    if not available:
        return None
    usage = repo.get_comment_template_usage(now, days=30)
    minimum = min(usage.get(text, 0) for text in available)
    candidates = [
        text for text in available if usage.get(text, 0) == minimum
    ]
    return rng.choice(candidates)


class ActionService:
    """执行单次会话中内容的互动动作"""

    def __init__(
        self,
        repo,
        settings,
        client,
        request,
        profile: dict,
        targets: dict[str, int],
        session_id: int,
        plan_date: str,
        rng,
        clock=None,
    ):
        self.repo = repo
        self.settings = settings
        self.client = client
        self.request = request
        self.profile = profile or {}
        self.targets = targets or {}
        self.session_id = session_id
        self.plan_date = plan_date
        self.rng = rng
        self.clock = clock
        self.self_uid = str(self.profile.get("self_uid") or "")
        self.following_uids = {
            str(uid) for uid in self.profile.get("following_uids", [])
        }
        self._coin_balance: int | None = None
        self._favorite_folder_loaded = False
        self._favorite_folder_id: int | None = None

    def _now(self):
        return local_now(self.clock)

    def remaining(self, action: str) -> int:
        target = int(self.targets.get(action, 0))
        used = self.repo.count_daily_action(self.plan_date, action)
        return max(0, target - used)

    def _target(self, action: str, content: dict) -> tuple[str, str]:
        if action == "follow":
            return "user", str(content.get("author_uid") or "")
        target_type = (
            "video" if content.get("item_type") == "video" else "dynamic"
        )
        return target_type, str(content.get("content_id") or "")

    def probabilities(self, content: dict) -> dict[str, float]:
        match = float(content.get("match_score") or 0.0)
        is_video = content.get("item_type") == "video"
        is_dynamic = content.get("item_type") == "dynamic"
        cold_start = bool(self.profile.get("cold_start"))

        def allowed(action: str) -> bool:
            if action not in self.settings.actions:
                return False
            if cold_start and action not in ("like",):
                return False
            return int(self.targets.get(action, 0)) > 0

        result = {action: 0.0 for action in ACTION_ORDER}
        if allowed("like"):
            result["like"] = min(0.35, max(0.05, 0.05 + 0.25 * match + 0.05 * 0.5))
        if is_video and match >= HIGH_MATCH and allowed("coin"):
            result["coin"] = min(0.10, max(0.03, 0.03 + 0.07 * match))
        if is_video and match >= HIGH_MATCH and allowed("favorite"):
            result["favorite"] = min(0.10, max(0.02, 0.02 + 0.08 * match))
        if match >= HIGH_MATCH and allowed("comment"):
            result["comment"] = min(0.04, max(0.01, 0.01 + 0.03 * match))
        author = str(content.get("author_uid") or "")
        if (
            match >= HIGH_MATCH
            and allowed("follow")
            and author
            and author != self.self_uid
            and author not in self.following_uids
        ):
            result["follow"] = min(0.03, max(0.01, 0.01 + 0.02 * match))
        if (
            is_dynamic
            and allowed("repost")
            and not _is_lottery_content(content)
        ):
            result["repost"] = 1.0
        return result

    def _eligible(
        self,
        action: str,
        content: dict,
        watched_seconds: float,
        watch_ratio: float,
    ) -> bool:
        if action not in self.settings.actions:
            return False
        if self.remaining(action) < 1:
            return False
        cold_start = bool(self.profile.get("cold_start"))
        if cold_start and action != "like":
            return False
        match = float(content.get("match_score") or 0.0)
        is_video = content.get("item_type") == "video"
        is_dynamic = content.get("item_type") == "dynamic"
        if action == "coin":
            if not (is_video and match >= HIGH_MATCH):
                return False
            if watch_ratio < 0.5 or watched_seconds < 30:
                return False
        elif action == "favorite":
            if not (is_video and match >= HIGH_MATCH):
                return False
        elif action == "comment":
            if match < HIGH_MATCH:
                return False
            if watch_ratio < 0.3 or watched_seconds < 15:
                return False
        elif action == "follow":
            author = str(content.get("author_uid") or "")
            if match < HIGH_MATCH or not author:
                return False
            if author == self.self_uid or author in self.following_uids:
                return False
        elif action == "repost":
            if not is_dynamic or _is_lottery_content(content):
                return False
        elif action != "like":
            return False
        target_type, target_id = self._target(action, content)
        if not target_id:
            return False
        if self.repo.action_exists(target_type, target_id, action):
            return False
        return True

    def _roll_probability(
        self,
        action: str,
        content: dict,
        watched_seconds: float,
        watch_ratio: float,
    ) -> bool:
        match = float(content.get("match_score") or 0.0)
        if action == "like":
            probability = 0.05 + 0.25 * match + 0.05 * watch_ratio
            probability = max(0.05, min(0.35, probability))
        elif action == "coin":
            probability = max(0.03, min(0.10, 0.03 + 0.07 * match))
        elif action == "favorite":
            probability = max(0.02, min(0.10, 0.02 + 0.08 * match))
        elif action == "comment":
            probability = max(0.01, min(0.04, 0.01 + 0.03 * match))
        elif action == "follow":
            probability = max(0.01, min(0.03, 0.01 + 0.02 * match))
        elif action == "repost":
            return True
        else:
            probability = max(0.04, min(0.10, 0.04 + 0.06 * match))
        return self.rng.random() < probability

    async def _get_coin_balance(self) -> int | None:
        if self._coin_balance is not None:
            return self._coin_balance
        try:
            balance = await self.request(
                "获取硬币余额失败",
                lambda: self.client.get_self_coins(),
            )
        except (CircuitBroken, ApiLimitExceeded):
            raise
        except Exception:
            return None
        if isinstance(balance, dict):
            balance = balance.get("money", 0)
        self._coin_balance = int(balance or 0)
        return self._coin_balance

    async def _get_default_favorite_folder(self) -> int | None:
        if self._favorite_folder_loaded:
            return self._favorite_folder_id
        self._favorite_folder_loaded = True
        if not self.self_uid.isdigit():
            return None
        try:
            response = await self.request(
                "获取收藏夹列表失败",
                lambda: self.client.get_video_favorite_folders(int(self.self_uid)),
            )
        except (CircuitBroken, ApiLimitExceeded):
            raise
        except Exception:
            return None
        folders = parse_favorite_folders(response)
        for folder in folders:
            if folder["is_default"] or "默认" in folder["title"]:
                try:
                    self._favorite_folder_id = int(folder["id"])
                except (TypeError, ValueError):
                    self._favorite_folder_id = None
                return self._favorite_folder_id
        return None

    async def maybe_execute(
        self,
        action: str,
        session_id: int,
        content: dict,
        watched_seconds: float,
        watch_ratio: float,
    ) -> dict | None:
        if not self._eligible(action, content, watched_seconds, watch_ratio):
            return None
        if not self._roll_probability(
            action, content, watched_seconds, watch_ratio
        ):
            return None

        amount = 1
        comment_text = ""
        favorite_folder = None
        if action == "coin":
            balance = await self._get_coin_balance()
            if balance is None:
                return None
            affordable = int(balance) - int(self.settings.min_coin_reserve)
            remaining = self.remaining("coin")
            if affordable < 1 or remaining < 1:
                return None
            if (
                remaining >= 2
                and affordable >= 2
                and self.rng.random() < 0.15
            ):
                amount = 2
        elif action == "favorite":
            favorite_folder = await self._get_default_favorite_folder()
            if favorite_folder is None:
                return None
        elif action == "comment":
            comment_text = choose_comment(
                self.repo, self.rng, content, self._now()
            )
            if not comment_text:
                return None

        target_type, target_id = self._target(action, content)
        now = self._now()
        action_id = self.repo.reserve_action(
            session_id,
            target_type,
            target_id,
            action,
            amount=amount,
            now=now,
            comment_text=comment_text,
        )
        if action_id is None:
            return None

        async def operation():
            if action == "like":
                if content.get("item_type") == "video":
                    return await self.client.like_video(content["bvid"])
                return await self.client.like_dynamic(content["dynamic_id"])
            if action == "coin":
                return await self.client.pay_coin_video(content["bvid"], amount)
            if action == "favorite":
                return await self.client.set_video_favorite(
                    content["bvid"], favorite_folder
                )
            if action == "comment":
                if content.get("item_type") == "video":
                    return await self.client.comment_video(
                        content["bvid"], comment_text
                    )
                return await self.client.comment_dynamic(
                    content["dynamic_id"], comment_text
                )
            if action == "follow":
                return await self.client.follow_user(int(content["author_uid"]))
            return await self.client.repost_dynamic(content["dynamic_id"])

        labels = {
            "like": "点赞失败",
            "coin": "投币失败",
            "favorite": "收藏失败",
            "comment": "评论失败",
            "follow": "关注失败",
            "repost": "转发失败",
        }
        try:
            await self.request(labels[action], operation, write=True)
        except ApiLimitExceeded as exc:
            self.repo.update_action(
                action_id, "failed", sanitize_error(exc), self._now()
            )
            raise
        except CircuitBroken as exc:
            status = "unknown" if exc.cause_kind == "unknown" else "failed"
            self.repo.update_action(
                action_id, status, sanitize_error(exc.reason or exc), self._now()
            )
            raise
        except Exception as exc:
            kind = classify_error(exc)
            status = "unknown" if kind == "unknown" else "failed"
            self.repo.update_action(
                action_id, status, sanitize_error(exc), self._now()
            )
            return {
                "action": action,
                "target_type": target_type,
                "target_id": target_id,
                "status": status,
                "amount": amount,
                "comment": comment_text,
            }
        self.repo.update_action(action_id, "success", None, self._now())
        if action == "coin" and self._coin_balance is not None:
            self._coin_balance -= amount
        if action == "follow":
            author = str(content.get("author_uid") or "")
            if author:
                self.following_uids.add(author)
        return {
            "action": action,
            "target_type": target_type,
            "target_id": target_id,
            "status": "success",
            "amount": amount,
            "comment": comment_text,
        }
