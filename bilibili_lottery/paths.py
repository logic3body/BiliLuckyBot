"""项目内所有数据文件的统一路径（不依赖当前工作目录）"""

import os
import pathlib

PROJECT_ROOT = pathlib.Path(__file__).resolve().parent.parent
DATA_ROOT = pathlib.Path(
    os.environ.get("BILI_LOTTERY_DATA_DIR") or str(PROJECT_ROOT)
).expanduser().resolve()

DYNAMICS_DIR = DATA_ROOT / "dynamics"
CLASSIFIED_DIR = DYNAMICS_DIR / "classified"
LATEST_FILE = DYNAMICS_DIR / "latest.json"

LOGS_DIR = DATA_ROOT / "logs"

CRAWLED_IDS_FILE = DATA_ROOT / "crawled_ids.json"
PARTICIPATED_FILE = DATA_ROOT / "participated.json"
NOTIFIED_WINNINGS_FILE = DATA_ROOT / "notified_winnings.json"
CREDENTIAL_FILE = DATA_ROOT / "credential.json"
STATE_DB_FILE = DATA_ROOT / "state.db"
BEHAVIOR_DB_FILE = DATA_ROOT / "behavior.db"
CLEAN_CHECKPOINT_FILE = DATA_ROOT / "clean_checkpoint.json"
RUN_LOCK_FILE = DATA_ROOT / ".run.lock"
CONFIG_FILE = DATA_ROOT / "config.py"
