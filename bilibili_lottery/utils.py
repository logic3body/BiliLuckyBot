"""
通用工具函数
"""

import json
import os
import pathlib
import tempfile
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

from .paths import (
    CREDENTIAL_FILE as CREDENTIAL_PATH,
    CRAWLED_IDS_FILE,
    LOGS_DIR,
    NOTIFIED_WINNINGS_FILE,
    PARTICIPATED_FILE,
)
from .redact import sanitize_error, sanitize_text

COMMENT_PRESETS = [
    "参与！",
    "冲冲冲！",
    "试试运气",
    "来啦来啦",
    "参与一下",
    "支持一下",
    "试试手气",
    "希望好运",
    "参与~",
    "来了来了",
]

LOGS_DIR.mkdir(parents=True, exist_ok=True)

MAX_LOG_DAYS = 7


def atomic_write_json(path: pathlib.Path, data, mode: int = 0o644):
    """先写入同目录临时文件，再原子替换目标 JSON 文件"""
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    tmp_path = pathlib.Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink()
        except FileNotFoundError:
            pass
        raise


def get_today_log_file():
    """获取今天的日志文件路径"""
    today = datetime.now().strftime("%Y-%m-%d")
    return LOGS_DIR / f"{today}.log"


def clean_old_logs() -> int:
    """清理超过 7 天的日志文件，返回删除数量"""
    cutoff = datetime.now() - timedelta(days=MAX_LOG_DAYS)
    removed = 0
    for log_file in LOGS_DIR.glob("*.log"):
        if log_file.is_file():
            mtime = datetime.fromtimestamp(log_file.stat().st_mtime)
            if mtime < cutoff:
                log_file.unlink()
                removed += 1
    return removed


def log_action(action: str, dyn_id: str, uid: int = None, result: str = "success", reason: str = None, extra: dict = None):
    """
    记录操作日志

    Args:
        action: 操作类型 (follow/repost/comment/like)
        dyn_id: 动态 ID
        uid: UP 主 UID
        result: 结果 (success/failed)
        reason: 失败原因
        extra: 额外信息
    """
    log_entry = {
        "time": datetime.now().isoformat(),
        "action": action,
        "dyn_id": str(dyn_id),
        "result": result,
    }
    if uid:
        log_entry["uid"] = str(uid)
    if reason:
        log_entry["reason"] = sanitize_text(reason, limit=300)
    if extra:
        log_entry["extra"] = extra

    log_file = get_today_log_file()
    with open(log_file, "a", encoding="utf-8") as f:
        f.write(json.dumps(log_entry, ensure_ascii=False) + "\n")


def load_crawled_ids(path: pathlib.Path = CRAWLED_IDS_FILE, max_count: int = 100) -> list:
    """加载已爬取动态 ID 列表"""
    if not path.exists():
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data.get("ids", [])[-max_count:]
    except (json.JSONDecodeError, IOError):
        return []


def save_crawled_ids(ids: list, path: pathlib.Path = CRAWLED_IDS_FILE, max_count: int = 100):
    """保存已爬取动态 ID 列表（保留最近 max_count 条）"""
    ids = ids[-max_count:]
    data = {"ids": ids}
    atomic_write_json(path, data)


def load_participated(path: pathlib.Path = PARTICIPATED_FILE) -> set:
    """加载已参与抽奖的动态 ID 集合"""
    if not path.exists():
        return set()
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return {str(item) for item in data.get("ids", []) if item is not None}
    except (json.JSONDecodeError, IOError):
        return set()


def save_participated(ids: set, path: pathlib.Path = PARTICIPATED_FILE):
    """保存已参与抽奖的动态 ID 集合"""
    data = {"ids": list(ids)}
    atomic_write_json(path, data)


def add_participated(dyn_id: str, path: pathlib.Path = None, memory: set = None):
    """添加已参与记录

    同时可更新内存中的集合，避免同一个进程内重复参与。

    Args:
        dyn_id: 动态 ID
        path: participated.json 路径，默认 None 为项目根目录
        memory: 内存中的已参与集合（可选），传入后同步更新
    """
    if path is None:
        path = PARTICIPATED_FILE
    ids = load_participated(path)
    ids.add(dyn_id)
    save_participated(ids, path)
    if memory is not None:
        memory.add(dyn_id)


def load_notified_winnings(path: pathlib.Path = NOTIFIED_WINNINGS_FILE) -> set:
    """加载已推送的中奖通知 ID 集合"""
    if not path.exists():
        return set()
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return set(data.get("ids", []))
    except (json.JSONDecodeError, IOError):
        return set()


def save_notified_winnings(ids: set, path: pathlib.Path = NOTIFIED_WINNINGS_FILE):
    """保存已推送的中奖通知 ID 集合"""
    data = {"ids": list(ids)}
    atomic_write_json(path, data)


def add_notified_winning(winning_id: str, path: pathlib.Path = NOTIFIED_WINNINGS_FILE):
    """添加已推送的中奖记录"""
    ids = load_notified_winnings(path)
    ids.add(winning_id)
    save_notified_winnings(ids, path)


def log_winning(notification: dict):
    """
    记录可能的中奖通知

    Args:
        notification: 包含 source, content, url, time, keyword 的字典
    """
    log_entry = {
        "time": notification.get("time", datetime.now().isoformat()),
        "action": "winning_check",
        "source": notification.get("source", ""),
        "content": notification.get("content", ""),
        "url": notification.get("url", ""),
        "keyword": notification.get("keyword", ""),
    }

    log_file = get_today_log_file()
    with open(log_file, "a", encoding="utf-8") as f:
        f.write(json.dumps(log_entry, ensure_ascii=False) + "\n")


# ─── credential 持久化与自动刷新 ─────────────────────────────

CREDENTIAL_FILE = CREDENTIAL_PATH


def load_credential() -> dict:
    """加载凭证，优先环境变量，其次 credential.json，回退到 config.py"""
    raw = os.environ.get("BILI_CREDENTIAL_JSON")
    if raw:
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError("BILI_CREDENTIAL_JSON 不是合法的 JSON") from exc
        if not isinstance(data, dict):
            raise ValueError("BILI_CREDENTIAL_JSON 必须是 JSON 对象")
        return data
    if CREDENTIAL_FILE.exists():
        try:
            with open(CREDENTIAL_FILE) as f:
                return json.load(f)
        except (json.JSONDecodeError, IOError):
            pass
    from .config_loader import load_config
    return dict(load_config().CREDENTIAL)


def save_credential(cred_data: dict, path: pathlib.Path | None = None):
    """保存凭证到 credential.json（原子写入，权限 0600）

    path 为 None 且通过 BILI_CREDENTIAL_JSON 注入凭证时，不写回磁盘，
    避免把用户刻意放在环境变量里的密钥意外落盘。
    """
    if path is None and os.environ.get("BILI_CREDENTIAL_JSON"):
        print(
            "使用 BILI_CREDENTIAL_JSON 注入凭证，已跳过写回文件；"
            "刷新后的凭证仅在当前进程有效"
        )
        return None
    target = pathlib.Path(path) if path is not None else CREDENTIAL_FILE
    atomic_write_json(target, cred_data, mode=0o600)
    return target


def credential_to_dict(cred) -> dict:
    """将 Credential 对象转为可保存的字典"""
    return {
        "sessdata": cred.sessdata,
        "bili_jct": cred.bili_jct,
        "buvid3": cred.buvid3,
        "buvid4": getattr(cred, "buvid4", "") or "",
        "dedeuserid": getattr(cred, "dedeuserid", "") or "",
        "ac_time_value": cred.ac_time_value,
    }


async def ensure_credential(cred=None):
    """创建并确保 credential 有效，自动刷新并保存

    刷新策略（两阶段）：
      1. 主动刷新 — 在 cookie 仍有效但即将过期时提前刷新
      2. 紧急刷新 — cookie 已过期时尝试用 refresh_token 抢救

    Args:
        cred: 可传入已有 Credential，否则从文件/config 加载

    Returns:
        有效的 Credential（已原地刷新）
    """
    from bilibili_api import Credential
    from .credential_refresh import refresh_credential

    if cred is None:
        data = load_credential()
        cred = Credential(**data)

    can_refresh = bool(cred.ac_time_value)

    # ── 阶段 1: 主动刷新（cookie 仍有效但即将过期） ──
    if can_refresh:
        try:
            refreshed = await refresh_credential(cred)
        except Exception:
            refreshed = False
        if refreshed:
            print("🔄 Cookie 即将过期，已自动刷新")
            save_credential(credential_to_dict(cred))
            print("✅ Cookie 刷新成功！")
            return cred

    # ── 阶段 2: cookie 已过期 → 紧急刷新 ──
    if not await cred.check_valid():
        if can_refresh:
            try:
                print("🔄 Cookie 已过期，正在尝试刷新...")
                await refresh_credential(cred, force=True)
                save_credential(credential_to_dict(cred))
                print("✅ Cookie 刷新成功！")
            except Exception as e:
                print(f"❌ Cookie 自动刷新失败: {sanitize_error(e)}")
                print("   请运行 python login_qrcode.py 重新登录")
        else:
            print("⚠ Cookie 已失效且缺少 ac_time_value，无法自动刷新")
            print("   请运行 python login_qrcode.py 重新登录")

    return cred


def serverchan_push(sckey: str, title: str, content: str) -> bool:
    """
    通过 Server酱 推送消息

    Args:
        sckey: Server酱 SCKEY
        title: 消息标题
        content: 消息内容

    Returns:
        bool: 是否推送成功
    """
    if not sckey:
        return False

    try:
        # 新版 Server酱 Turbo: key 以 SCT 开头
        if sckey.startswith("SCT"):
            url = f"https://sctapi.ftqq.com/{sckey}.send"
            data = urllib.parse.urlencode({
                "title": title,
                "desp": content,
            }).encode("utf-8")
        else:
            # 旧版 Server酱
            url = f"https://sc.ftqq.com/{sckey}.send"
            data = urllib.parse.urlencode({
                "text": title,
                "desp": content,
            }).encode("utf-8")

        req = urllib.request.Request(url, data=data, method="POST")
        req.add_header("Content-Type", "application/x-www-form-urlencoded")

        with urllib.request.urlopen(req, timeout=10) as response:
            result = json.loads(response.read().decode("utf-8"))
            return result.get("errno", 0) == 0 or result.get("code", 0) == 0

    except Exception as e:
        print(f"Server酱推送失败: {sanitize_error(e)}")
        return False