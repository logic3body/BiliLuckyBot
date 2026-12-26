"""B站 API 客户端：集中封装凭证、接口调用、重试与退避"""

import asyncio
import random

import aiohttp
from bilibili_api import (
    Credential,
    dynamic,
    favorite_list,
    homepage,
    search,
    session,
    user,
    video,
)
from bilibili_api.comment import CommentResourceType, send_comment
from bilibili_api.dynamic import DynamicType
from bilibili_api.exceptions import (
    ArgsException,
    CredentialNoAcTimeValueException,
    CredentialNoBiliJctException,
    CredentialNoBuvid3Exception,
    CredentialNoBuvid4Exception,
    CredentialNoDedeUserIDException,
    CredentialNoSessdataException,
    LoginError,
    NetworkException,
    ResponseCodeException,
)
from bilibili_api.utils.network import Api
from bilibili_api.utils.utils import get_api

from .parser import parse_opus_page_links

DYNAMIC_API = get_api("dynamic")
_OPUS_PAGE_TIMEOUT = aiohttp.ClientTimeout(total=20)
RISK_CONTROL_CODES = {-352, -412}
AUTH_ERROR_CODES = {-101, -111}
RETRYABLE_RESPONSE_CODES = {4101133}
AUTH_EXCEPTIONS = (
    CredentialNoAcTimeValueException,
    CredentialNoBiliJctException,
    CredentialNoBuvid3Exception,
    CredentialNoBuvid4Exception,
    CredentialNoDedeUserIDException,
    CredentialNoSessdataException,
    LoginError,
)
RETRYABLE_EXCEPTIONS = (
    NetworkException,
    aiohttp.ClientError,
    asyncio.TimeoutError,
    ConnectionError,
)


def _resolve_dynamic_comment_target(
    info: dict,
    dynamic_id: str,
) -> tuple[int, CommentResourceType]:
    """从动态详情解析真实评论资源类型和 ID（图文、专栏与普通动态不同）"""
    item = info.get("item") if isinstance(info, dict) else None
    item = item if isinstance(item, dict) else (info if isinstance(info, dict) else {})
    basic = item.get("basic") if isinstance(item.get("basic"), dict) else {}

    raw_id = (
        basic.get("comment_id_str")
        or basic.get("comment_id")
        or basic.get("rid_str")
        or basic.get("rid")
    )
    try:
        oid = int(raw_id)
    except (TypeError, ValueError):
        oid = int(dynamic_id)

    raw_type = basic.get("comment_type")
    try:
        comment_type = CommentResourceType(int(raw_type))
    except (TypeError, ValueError):
        comment_type = CommentResourceType.DYNAMIC
    return oid, comment_type


class BiliStopTaskError(RuntimeError):
    """需要立即停止当前任务的B站错误"""


class BiliRiskControlError(BiliStopTaskError):
    """B站接口触发风控，应停止当前任务"""


class BiliAuthError(BiliStopTaskError):
    """B站 Cookie 或登录凭证失效"""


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
                code = self._response_code(exc)
                if isinstance(exc, ResponseCodeException) and code in RISK_CONTROL_CODES:
                    raise BiliRiskControlError(
                        f"{label}：触发B站风控（code={code}），已停止重试，"
                        "请暂停操作并稍后再试"
                    ) from exc
                if isinstance(exc, AUTH_EXCEPTIONS) or (
                    isinstance(exc, ResponseCodeException)
                    and code in AUTH_ERROR_CODES
                ):
                    raise BiliAuthError(
                        f"{label}：Cookie/登录凭证已失效，请重新登录或更新凭证"
                    ) from exc
                if isinstance(exc, ArgsException):
                    raise
                retryable = isinstance(exc, RETRYABLE_EXCEPTIONS) or (
                    isinstance(exc, ResponseCodeException)
                    and code in RETRYABLE_RESPONSE_CODES
                )
                if not retryable:
                    raise
                if attempt < retries - 1:
                    wait = base_delay * (2 ** attempt) + random.uniform(1, 2)
                    print(f"{label}，{wait:.1f}秒后重试... ({attempt + 1}/{retries})")
                    await asyncio.sleep(wait)
                else:
                    raise

    @staticmethod
    def _response_code(exc: Exception):
        if not isinstance(exc, ResponseCodeException):
            return None
        try:
            return int(exc.code)
        except (TypeError, ValueError):
            return exc.code

    async def check_cookie_valid(self) -> bool:
        """检查当前凭证是否有效"""
        return await self._call(
            "检查凭证失败",
            self.credential.check_valid,
            base_delay=2.0,
        )

    async def get_self_info(self) -> dict:
        """获取当前登录账号信息"""
        return await self._call(
            "获取用户信息失败",
            lambda: user.get_self_info(self.credential),
        )

    async def get_self_history(self, page_num: int = 1, per_page_item: int = 100) -> dict:
        """获取当前账号浏览历史"""
        return await self._call(
            "获取历史记录失败",
            lambda: user.get_self_history(
                page_num=page_num,
                per_page_item=per_page_item,
                credential=self.credential,
            ),
        )

    async def get_self_coins(self) -> int:
        """获取当前账号硬币余额"""
        return await self._call(
            "获取硬币余额失败",
            lambda: user.get_self_coins(self.credential),
        )

    async def get_homepage_videos(self) -> dict:
        """获取首页推荐视频"""
        return await self._call(
            "获取首页推荐失败",
            lambda: homepage.get_videos(credential=self.credential),
        )

    async def get_user_followings(
        self, uid: int, page: int = 1, page_size: int = 100
    ) -> dict:
        """获取账号关注列表"""
        return await self._call(
            "获取关注列表失败",
            lambda: user.User(uid=int(uid), credential=self.credential)
            .get_followings(pn=page, ps=page_size),
        )

    async def get_video_favorite_folders(self, uid: int) -> dict:
        """获取视频收藏夹列表"""
        return await self._call(
            "获取收藏夹列表失败",
            lambda: favorite_list.get_video_favorite_list(
                uid=int(uid),
                credential=self.credential,
            ),
        )

    async def get_video_favorite_content(
        self, media_id: int, page: int = 1
    ) -> dict:
        """获取视频收藏夹内容"""
        return await self._call(
            "获取收藏夹内容失败",
            lambda: favorite_list.get_video_favorite_list_content(
                media_id=int(media_id),
                page=page,
                credential=self.credential,
            ),
        )

    async def search_videos(
        self, keyword: str, page: int = 1, page_size: int = 20
    ) -> dict:
        """按关键词搜索视频"""
        return await self._call(
            "搜索视频失败",
            lambda: search.search_by_type(
                keyword=keyword,
                search_type=search.SearchObjectType.VIDEO,
                page=page,
                page_size=page_size,
            ),
        )

    async def get_video_info(self, bvid: str) -> dict:
        """获取视频详情"""
        return await self._call(
            "获取视频详情失败",
            lambda: video.Video(
                bvid=bvid,
                credential=self.credential,
            ).get_info(),
        )

    async def get_video_tags(self, bvid: str) -> list:
        """获取视频标签"""
        return await self._call(
            "获取视频标签失败",
            lambda: video.Video(
                bvid=bvid,
                credential=self.credential,
            ).get_tags(),
        )

    async def get_video_relation(self, bvid: str) -> dict:
        """获取视频与当前账号的关系"""
        return await self._call(
            "获取视频关系失败",
            lambda: video.Video(
                bvid=bvid,
                credential=self.credential,
            ).get_relation(),
        )

    async def like_video(self, bvid: str) -> None:
        """点赞视频"""
        await self._call(
            "点赞视频失败",
            lambda: video.Video(
                bvid=bvid,
                credential=self.credential,
            ).like(status=True),
            base_delay=2.0,
        )

    async def pay_coin_video(self, bvid: str, num: int = 1) -> None:
        """给视频投币"""
        await self._call(
            "投币失败",
            lambda: video.Video(
                bvid=bvid,
                credential=self.credential,
            ).pay_coin(num=num, like=False),
            base_delay=2.0,
        )

    async def set_video_favorite(self, bvid: str, media_id: int) -> None:
        """收藏视频到指定收藏夹"""
        await self._call(
            "收藏视频失败",
            lambda: video.Video(
                bvid=bvid,
                credential=self.credential,
            ).set_favorite(add_media_ids=[int(media_id)]),
            base_delay=2.0,
        )

    async def report_watch_history(
        self, bvid: str, progress: int = 0, cid: int | None = None
    ) -> None:
        """上报视频观看进度"""
        await self._call(
            "上报观看进度失败",
            lambda: video.Video(
                bvid=bvid,
                credential=self.credential,
            ).report_watch_history(
                progress=int(progress),
                page_index=0 if cid is None else None,
                cid=int(cid) if cid is not None else None,
            ),
            base_delay=2.0,
        )

    async def comment_video(self, bvid: str, content: str) -> None:
        """评论视频"""
        async def operation():
            aid = video.Video(bvid=bvid, credential=self.credential).get_aid()
            return await send_comment(
                text=content,
                oid=int(aid),
                type_=CommentResourceType.VIDEO,
                credential=self.credential,
            )

        await self._call("评论视频失败", operation, base_delay=2.0)

    async def get_at_notifications(self) -> dict:
        """获取 @ 我的通知"""
        return await self._call(
            "获取通知失败",
            lambda: session.get_at(self.credential),
        )

    async def get_private_sessions(self, session_type: int = 1) -> dict:
        """获取最近私信会话列表"""
        return await self._call(
            "获取私信列表失败",
            lambda: session.get_sessions(
                self.credential, session_type=int(session_type)
            ),
        )

    async def get_private_messages(
        self,
        talker_id: int,
        session_type: int = 1,
        begin_seqno: int = 0,
    ) -> dict:
        """获取指定会话的最近私信消息"""
        return await self._call(
            "获取私信消息失败",
            lambda: session.fetch_session_msgs(
                int(talker_id),
                self.credential,
                session_type=int(session_type),
                begin_seqno=int(begin_seqno),
            ),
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
        """评论动态，先按实际评论类型与资源 ID 发送评论"""
        async def operation():
            info = await dynamic.Dynamic(
                dynamic_id=str(dynamic_id),
                credential=self.credential,
            ).get_info()
            oid, comment_type = _resolve_dynamic_comment_target(
                info, str(dynamic_id)
            )
            return await send_comment(
                text=content,
                oid=oid,
                type_=comment_type,
                credential=self.credential,
            )

        await self._call("评论失败", operation, base_delay=2.0)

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
