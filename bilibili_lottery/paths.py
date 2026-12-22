"""项目内所有数据文件的统一路径（不依赖当前工作目录）"""

import os
import pathlib

PROJECT_ROOT = pathlib.Path(__file__).resolve().parent.parent


def resolve_data_root(project_root: pathlib.Path = PROJECT_ROOT, env=None) -> pathlib.Path:
    """优先使用显式配置；存在 data/config.py 时自动使用 Docker 部署目录"""
    env = os.environ if env is None else env
    configured = env.get("BILI_LOTTERY_DATA_DIR")
    if configured:
        return pathlib.Path(configured).expanduser().resolve()
    deployed_data = project_root / "data"
    if (deployed_data / "config.py").is_file():
        return deployed_data.resolve()
    return project_root.resolve()


DATA_ROOT = resolve_data_root(PROJECT_ROOT, os.environ)

DYNAMICS_DIR = DATA_ROOT / "dynamics"
CLASSIFIED_DIR = DYNAMICS_DIR / "classified"
LATEST_FILE = DYNAMICS_DIR / "latest.json"

LOGS_DIR = DATA_ROOT / "logs"

CRAWLED_IDS_FILE = DATA_ROOT / "crawled_ids.json"
PARTICIPATED_FILE = DATA_ROOT / "participated.json"
NOTIFIED_WINNINGS_FILE = DATA_ROOT / "notified_winnings.json"
CREDENTIAL_FILE = pathlib.Path(
    os.environ.get("BILI_CREDENTIAL_FILE")
    or str(DATA_ROOT / "credential.json")
).expanduser().resolve()
STATE_DB_FILE = DATA_ROOT / "state.db"
BEHAVIOR_DB_FILE = DATA_ROOT / "behavior.db"
CLEAN_CHECKPOINT_FILE = DATA_ROOT / "clean_checkpoint.json"
RUN_LOCK_FILE = DATA_ROOT / ".run.lock"
CONFIG_FILE = DATA_ROOT / "config.py"
JOB_RUNS_FILE = DATA_ROOT / "job_runs.json"
