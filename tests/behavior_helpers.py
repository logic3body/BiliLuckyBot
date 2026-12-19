from datetime import timedelta
from types import SimpleNamespace


class FakeClock:
    def __init__(self, start):
        self.now = start
        self.elapsed = 0.0

    def __call__(self):
        return self.now

    async def sleep(self, seconds):
        self.now = self.now + timedelta(seconds=seconds)
        self.elapsed += seconds

    def monotonic(self):
        return self.elapsed


class FixedRng:
    def __init__(self, random_value=0.0, choice_value=None):
        self.random_value = random_value
        self.choice_value = choice_value

    def random(self):
        return self.random_value

    def randint(self, start, end):
        return start

    def uniform(self, start, end):
        return start

    def choice(self, seq):
        if self.choice_value is not None:
            return self.choice_value
        return seq[0]

    def choices(self, seq, weights=None, k=1):
        picked = self.choice_value if self.choice_value is not None else seq[0]
        return [picked for _ in range(k)]


class FakeClient:
    def __init__(self):
        self.credential = SimpleNamespace(dedeuserid="999")
        self.self_info = {"mid": 999, "name": "me"}
        self.history_pages = [{"list": []}]
        self.followings = {"list": []}
        self.favorite_folders = {"list": []}
        self.favorite_contents = {}
        self.homepage = {"item": []}
        self.follow_feed = {"items": []}
        self.hot_dynamics = []
        self.search_results = {}
        self.video_infos = {}
        self.video_tags = {}
        self.coins = 100
        self.read_calls = []
        self.write_calls = []
        self.write_attempts = []
        self.read_errors = {}
        self.write_errors = {}

    def _maybe_raise(self, errors, name):
        error = errors.get(name)
        if isinstance(error, list) and error:
            error = error.pop(0)
        if error:
            raise error

    async def _read(self, name, *args):
        self.read_calls.append((name, args))
        self._maybe_raise(self.read_errors, name)

    async def _write(self, name, *args):
        self.write_attempts.append((name, args))
        self._maybe_raise(self.write_errors, name)
        self.write_calls.append((name, args))
        return True

    async def check_cookie_valid(self):
        return True

    async def get_self_info(self):
        await self._read("get_self_info")
        return self.self_info

    async def get_self_history(self, page_num=1, per_page_item=100):
        await self._read("get_self_history", page_num, per_page_item)
        if page_num <= len(self.history_pages):
            return self.history_pages[page_num - 1]
        return {"list": []}

    async def get_self_coins(self):
        await self._read("get_self_coins")
        return self.coins

    async def get_homepage_videos(self):
        await self._read("get_homepage_videos")
        return self.homepage

    async def get_user_followings(self, uid, page=1, page_size=100):
        await self._read("get_user_followings", uid, page, page_size)
        return self.followings

    async def get_video_favorite_folders(self, uid):
        await self._read("get_video_favorite_folders", uid)
        return self.favorite_folders

    async def get_video_favorite_content(self, media_id, page=1):
        await self._read("get_video_favorite_content", media_id, page)
        value = self.favorite_contents.get(media_id)
        if isinstance(value, list):
            if page <= len(value):
                return value[page - 1]
            return {"medias": []}
        return value or {"medias": []}

    async def search_videos(self, keyword, page=1, page_size=20):
        await self._read("search_videos", keyword, page, page_size)
        return self.search_results.get(keyword, {"result": []})

    async def get_video_info(self, bvid):
        await self._read("get_video_info", bvid)
        return self.video_infos.get(bvid, {})

    async def get_video_tags(self, bvid):
        await self._read("get_video_tags", bvid)
        return self.video_tags.get(bvid, [])

    async def get_video_relation(self, bvid):
        await self._read("get_video_relation", bvid)
        return {}

    async def get_follow_feed_page(self, offset=None):
        await self._read("get_follow_feed_page", offset)
        return self.follow_feed

    async def get_hot_dynamics(self, page=1):
        await self._read("get_hot_dynamics", page)
        return self.hot_dynamics

    async def like_video(self, bvid):
        await self._write("like_video", bvid)

    async def like_dynamic(self, dynamic_id):
        await self._write("like_dynamic", dynamic_id)

    async def pay_coin_video(self, bvid, num=1):
        await self._write("pay_coin_video", bvid, num)
        self.coins -= num

    async def set_video_favorite(self, bvid, media_id):
        await self._write("set_video_favorite", bvid, media_id)

    async def comment_video(self, bvid, content):
        await self._write("comment_video", bvid, content)

    async def comment_dynamic(self, dynamic_id, content):
        await self._write("comment_dynamic", dynamic_id, content)

    async def follow_user(self, uid):
        await self._write("follow_user", uid)
        return True

    async def repost_dynamic(self, dynamic_id, content="转发动态"):
        await self._write("repost_dynamic", dynamic_id, content)

    async def report_watch_history(self, bvid, progress=0, cid=None):
        await self._write("report_watch_history", bvid, progress, cid)


async def noop_request(label, operation, write=False):
    return await operation()


def make_video(
    bvid,
    title="测试视频",
    author_uid="100",
    author_name="UP",
    tid=188,
    duration=120,
    pub_ts=1797000000,
    desc="",
):
    return {
        "bvid": bvid,
        "aid": bvid[-3:] if bvid[-3:].isdigit() else "1",
        "title": title,
        "desc": desc,
        "owner": {"mid": int(author_uid), "name": author_name},
        "tid": tid,
        "duration": duration,
        "pubdate": pub_ts,
        "cid": "12345",
        "rights": {},
    }


def make_homepage_item(bvid, title="测试视频", mid=100, tid=188, duration=120, **extra):
    item = {
        "bvid": bvid,
        "aid": bvid[-3:] if bvid[-3:].isdigit() else "1",
        "title": title,
        "desc": extra.pop("desc", ""),
        "owner": {"mid": mid, "name": "UP"},
        "tid": tid,
        "duration": duration,
        "pubdate": 1797000000,
    }
    item.update(extra)
    return item


def make_profile(
    self_uid="999",
    cold_start=False,
    keywords=None,
    tids=None,
    preferred_ups=None,
    following_uids=None,
    excluded_uids=None,
    exclude_keywords=None,
):
    return {
        "generated_at": "2026-12-19T00:00:00",
        "self_uid": str(self_uid),
        "signal_count": 20 if not cold_start else 1,
        "cold_start": cold_start,
        "keywords": keywords or {"编程": 2.0},
        "tids": tids or {"188": 2.0},
        "preferred_ups": preferred_ups or {},
        "following_uids": [str(uid) for uid in (following_uids or [])],
        "excluded_uids": [str(uid) for uid in (excluded_uids or [])],
        "exclude_keywords": exclude_keywords or ["抽奖", "开奖", "福利", "转发", "中奖"],
        "config_keywords": ["编程"],
        "config_tids": [188],
        "config_ups": [],
        "sources": {
            "history": {"ok": True, "count": 10, "error": ""},
            "followings": {"ok": True, "count": 5, "error": ""},
            "favorites": {"ok": True, "count": 5, "error": ""},
        },
    }
