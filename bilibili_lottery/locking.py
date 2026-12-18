"""进程级单实例锁，避免 cron 并发运行任务"""

import errno
import fcntl
import os
import pathlib
from contextlib import contextmanager

from .paths import RUN_LOCK_FILE


class AlreadyRunningError(RuntimeError):
    """已有另一个任务持有运行锁"""


@contextmanager
def run_lock(path: pathlib.Path = RUN_LOCK_FILE):
    """获取非阻塞排他文件锁，退出上下文时自动释放"""
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+", encoding="utf-8") as lock_file:
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN):
                raise
            lock_file.seek(0)
            pid = lock_file.read().strip()
            message = "已有另一个任务正在运行，本次执行跳过"
            if pid:
                message += f" (PID: {pid})"
            raise AlreadyRunningError(message) from None

        try:
            lock_file.seek(0)
            lock_file.truncate()
            lock_file.write(f"{os.getpid()}\n")
            lock_file.flush()
            yield
        finally:
            try:
                lock_file.seek(0)
                lock_file.truncate()
                lock_file.flush()
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
