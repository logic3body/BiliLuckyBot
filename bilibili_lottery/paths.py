"""项目内所有数据文件的统一路径（不依赖当前工作目录）"""

import pathlib

PROJECT_ROOT = pathlib.Path(__file__).resolve().parent.parent

DYNAMICS_DIR = PROJECT_ROOT / "dynamics"
CLASSIFIED_DIR = DYNAMICS_DIR / "classified"
LATEST_FILE = DYNAMICS_DIR / "latest.json"

LOGS_DIR = PROJECT_ROOT / "logs"

CRAWLED_IDS_FILE = PROJECT_ROOT / "crawled_ids.json"
PARTICIPATED_FILE = PROJECT_ROOT / "participated.json"
NOTIFIED_WINNINGS_FILE = PROJECT_ROOT / "notified_winnings.json"
CREDENTIAL_FILE = PROJECT_ROOT / "credential.json"
STATE_DB_FILE = PROJECT_ROOT / "state.db"
RUN_LOCK_FILE = PROJECT_ROOT / ".run.lock"
