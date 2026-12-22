"""旧版 JSON 状态迁移命令：导入 state.db 并归档旧文件"""

from __future__ import annotations

import json
import pathlib
from datetime import datetime

from .paths import CRAWLED_IDS_FILE, PARTICIPATED_FILE
from .state import StateStore


def _load_ids(path: pathlib.Path) -> list[str] | None:
    """读取旧版 JSON 中的 ids，解析失败返回 None"""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("ids", []), list):
        return None
    return [str(item) for item in data.get("ids", []) if item]


def _archive(path: pathlib.Path) -> pathlib.Path:
    """把旧文件重命名为 .imported 备份，重名时追加时间戳"""
    backup = path.with_name(f"{path.name}.imported")
    if backup.exists():
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = path.with_name(f"{path.name}.imported-{timestamp}")
    path.rename(backup)
    return backup


def cmd_migrate(
    confirm: bool = False,
    store: StateStore | None = None,
    participated_path: pathlib.Path = PARTICIPATED_FILE,
    crawled_path: pathlib.Path = CRAWLED_IDS_FILE,
) -> int:
    """把旧版 participated.json / crawled_ids.json 导入 state.db

    默认只预览，传入 confirm=True 才归档旧文件。
    """
    participated_path = pathlib.Path(participated_path)
    crawled_path = pathlib.Path(crawled_path)
    owns_store = store is None
    if store is None:
        store = StateStore()
    try:
        tasks = (
            ("已参与记录", participated_path, store.import_legacy),
            ("已爬取记录", crawled_path, store.import_legacy_crawled_ids),
        )
        archived_any = False
        for label, path, importer in tasks:
            if not path.exists():
                continue
            ids = _load_ids(path)
            if ids is None:
                print(f"{label} {path.name}: JSON 解析失败，跳过（不会归档）")
                continue
            imported = importer(path)
            print(
                f"{label} {path.name}: 共 {len(ids)} 条，"
                f"新增导入 {imported} 条"
            )
            if confirm:
                backup = _archive(path)
                archived_any = True
                print(f"  已归档为 {backup.name}")
        if not confirm:
            print("预览模式：未修改旧文件；确认迁移请运行 python fetch.py migrate --confirm")
        elif not archived_any:
            print("没有需要归档的旧状态文件")
        return 0
    finally:
        if owns_store:
            store.close()
