"""B站 API 客户端：集中封装凭证、接口调用、重试与退避"""

import asyncio
import random

import aiohttp
from bilibili_api import Credential, dynamic, search, session, user
from bilibili_api.comment import CommentResourceType, send_comment
from bilibili_api.dynamic import DynamicType
from bilibili_api.utils.network import Api
from bilibili_api.utils.utils import get_api

from .parser import parse_opus_page_links

DYNAMIC_API = get_api("dynamic")
_OPUS_PAGE_TIMEOUT = aiohttp.ClientTimeout(total=20)


class BiliClient:
    """B站 API 调用封装

    所有请求统一通过本类发出，并采用相同的重试与退避策略。
    """

    def __init__(self, credential: Credential, max_retries: int = 3):
        self.credential = credential
        self.max_retries = max_retries

    async def _call(self, label: str, operation, base_delay: float = 3.0):
        retries = max(1, self.max_retries)
        for attempt in range(retries):
            try:
                return await operation()
            except Exception as exc:
                if attempt < retries - 1:
                    wait = (attempt + 1) * base_delay + random.uniform(1, 2)
                    print(f"{label}，{wait:.1f}秒后重试... ({attempt + 1}/{retries})")
                    await asyncio.sleep(wait)
                else:
                    raise

    async def check_cookie_valid(self) -> bool:
        """检查当前凭证是否有效"""
        return await self.credential.check_valid()

    async def get_self_info(self) -> dict:
        """获取当前登录账号信息"""
        return await self._call(
            "获取用户信息失败",
            lambda: user.get_self_info(self.credential),
        )

    async def get_at_notifications(self) -> dict:
        """获取 @ 我的通知"""
        return await self._call(
            "获取通知失败",
            lambda: session.get_at(self.credential),
        )

    async def get_hot_dynamics(self, page: int = 1) -> list:
        """获取热门动态列表"""
        api = DYNAMIC_API["info"]["hot_dynamics"]
        params = {"page": page, "features": "itemOpusStyle"}
        result = await self._call(
            "获取热门动态失败",
            lambda: Api(**api, credential=self.credential)
            .update_params(**params)
            .result,
        )
        return (result or {}).get("items", [])

    async def get_user_dynamic_list(self, uid: int) -> list:
        """获取指定 UP 主第一页动态对象列表"""
        return await self._call(
            "获取动态列表失败",
            lambda: dynamic.get_dynamic_page_list(
                host_mid=uid,
                credential=self.credential,
            ),
        )

    async def get_opus_info(self, dynamic_obj) -> dict:
        """获取动态对象对应的 opus 详情"""
        return await self._call(
            "获取动态详情失败",
            lambda: dynamic_obj.turn_to_opus().get_info(),
        )

    async def get_follow_feed_page(self, offset=None) -> dict:
        """获取关注动态流的一页数据"""
        return await self._call(
            "获取关注动态失败",
            lambda: dynamic.get_dynamic_page_info(
                credential=self.credential,
                _type=DynamicType.ALL,
                offset=offset,
            ),
        )

    async def get_user_feed_page(self, uid: int, offset=None) -> dict:
        """获取指定用户动态流的一页数据（新版空间动态接口）"""
        return await self._call(
            "获取动态失败",
            lambda: user.User(
                uid=uid,
                credential=self.credential,
            ).get_dynamics_new(offset=str(offset or "")),
        )

    async def get_opus_page_links(self, dynamic_id: str) -> list:
        """获取图文动态页面正文中的动态链接"""
        async def operation():
            url = f"https://www.bilibili.com/opus/{dynamic_id}"
            headers = {
                "User-Agent": (
                    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
                ),
                "Referer": "https://www.bilibili.com/",
            }
            async with aiohttp.ClientSession(
                timeout=_OPUS_PAGE_TIMEOUT,
                headers=headers,
            ) as client:
                async with client.get(url) as response:
                    if response.status != 200:
                        raise RuntimeError(f"HTTP {response.status}")
                    html = await response.text()
            return parse_opus_page_links(html)

        return await self._call(
            "获取图文正文失败",
            operation,
            base_delay=2.0,
        )

    async def search_users(
        self,
        keyword: str,
        page: int = 1,
        page_size: int = 20,
    ) -> dict:
        """按关键词搜索用户，用于发现潜在抽奖汇总账号"""
        return await self._call(
            "搜索用户失败",
            lambda: search.search_by_type(
                keyword=keyword,
                search_type=search.SearchObjectType.USER,
                page=page,
                page_size=page_size,
            ),
        )

    async def get_dynamic_info(self, dynamic_id: str) -> dict:
        """获取单条动态详情"""
        return await self._call(
            "获取动态失败",
            lambda: dynamic.Dynamic(
                dynamic_id=dynamic_id,
                credential=self.credential,
            ).get_info(),
        )

    async def follow_user(self, uid: int) -> bool:
        """关注用户；返回 True 表示新关注，False 表示已关注"""
        async def operation():
            try:
                await user.User(
                    uid=uid,
                    credential=self.credential,
                ).modify_relation(user.RelationType.SUBSCRIBE)
                return True
            except Exception as exc:
                if "22014" in str(exc):
                    return False
                raise

        return await self._call("关注失败", operation, base_delay=2.0)

    async def repost_dynamic(
        self,
        dynamic_id: str,
        content: str = "转发动态",
    ) -> None:
        """转发动态（新版 Web 动态发布接口）"""
        async def operation():
            api = Api(
                url="https://api.bilibili.com/x/dynamic/feed/create/dyn",
                method="POST",
                verify=True,
                no_csrf=True,
                json_body=True,
                credential=self.credential,
            )
            api.update_params(
                platform="web",
                csrf=self.credential.bili_jct,
            )
            api.update_data(
                dyn_req={
                    "scene": 4,
                    "content": {
                        "contents": [
                            {
                                "raw_text": content,
                                "type": 1,
                                "biz_id": "",
                            }
                        ]
                    },
                    "meta": {
                        "app_meta": {
                            "from": "create.dynamic.web",
                            "mobi_app": "web",
                        }
                    },
                },
                web_repost_src={"dyn_id_str": str(dynamic_id)},
            )
            return await api.result

        await self._call("转发失败", operation)

    async def comment_dynamic(self, dynamic_id: str, content: str) -> None:
        """评论动态"""
        await self._call(
            "评论失败",
            lambda: send_comment(
                text=content,
                oid=int(dynamic_id),
                type_=CommentResourceType.DYNAMIC,
                credential=self.credential,
            ),
            base_delay=2.0,
        )

    async def like_dynamic(self, dynamic_id: str) -> None:
        """点赞动态"""
        await self._call(
            "点赞失败",
            lambda: dynamic.Dynamic(
                dynamic_id=dynamic_id,
                credential=self.credential,
            ).set_like(),
            base_delay=2.0,
        )

    async def delete_dynamic(self, dynamic_id: str) -> None:
        """删除动态"""
        await self._call(
            "删除动态失败",
            lambda: dynamic.Dynamic(
                dynamic_id=dynamic_id,
                credential=self.credential,
            ).delete(),
            base_delay=2.0,
        )


async def get_hot_dynamics(
    credential: Credential,
    page: int = 1,
    retry: int = 3,
) -> list:
    """兼容入口：获取热门动态列表"""
    return await BiliClient(credential, max_retries=retry).get_hot_dynamics(page=page)
