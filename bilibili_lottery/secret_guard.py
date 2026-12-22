"""检查暂存区或已跟踪文件中是否包含凭据，防止误提交"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

from .redact import sanitize_text

ROOT = Path(__file__).resolve().parent.parent

FORBIDDEN_NAMES = {
    "config.py",
    "credential.json",
    "state.db",
    "state.db-wal",
    "state.db-shm",
    "behavior.db",
    "behavior.db-wal",
    "behavior.db-shm",
    "job_runs.json",
    "participated.json",
    "crawled_ids.json",
    "notified_winnings.json",
    "clean_checkpoint.json",
    "qrcode.png",
    ".run.lock",
}
FORBIDDEN_PREFIXES = ("data/",)
FORBIDDEN_SUFFIXES = (".imported",)

_PLACEHOLDER_HINTS = (
    "your_",
    "_here",
    "placeholder",
    "example",
    "changeme",
    "change_me",
    "replace_me",
    "<",
    ">",
)

_PATTERNS = (
    (
        "疑似 SESSDATA 凭证",
        re.compile(r"SESSDATA=[A-Za-z0-9%_.*-]{30,}", re.IGNORECASE),
    ),
    (
        "疑似 bili_jct 凭证",
        re.compile(r"bili_jct=[A-Za-z0-9%_.*-]{20,}", re.IGNORECASE),
    ),
    (
        "疑似 DedeUserID 凭证",
        re.compile(r"DedeUserID=[0-9]{10,}", re.IGNORECASE),
    ),
    (
        "疑似刷新令牌",
        re.compile(
            r"(?:ac_time_value|refresh_token)=[A-Za-z0-9%_.*-]{20,}",
            re.IGNORECASE,
        ),
    ),
    (
        "疑似凭证配置",
        re.compile(
            r"""["']?(?:sessdata|bili_jct|ac_time_value|dedeuserid|
                serverchan_sckey|refresh_token)["']?\s*[:=]\s*
                ["'][^"'\s]{20,}["']""",
            re.IGNORECASE | re.VERBOSE,
        ),
    ),
    (
        "疑似 Server酱 SCKEY",
        re.compile(r"\bSCT\d+T[A-Za-z0-9]{10,}\b"),
    ),
)


def forbidden_path_reason(path: str) -> str | None:
    """路径命中敏感运行文件时返回原因"""
    normalized = str(path).replace("\\", "/")
    if normalized.startswith("./"):
        normalized = normalized[2:]
    normalized = normalized.lstrip("/")
    if normalized.startswith(FORBIDDEN_PREFIXES):
        return "禁止提交运行数据目录"
    if normalized.endswith(FORBIDDEN_SUFFIXES):
        return "禁止提交迁移备份文件"
    name = normalized.rsplit("/", 1)[-1]
    if name in FORBIDDEN_NAMES:
        return "禁止提交凭据/运行数据文件"
    return None


def _is_placeholder(match: re.Match) -> bool:
    matched = match.group(0).lower()
    return any(hint in matched for hint in _PLACEHOLDER_HINTS)


def scan_text(text: str) -> list[tuple[int, str]]:
    """扫描文本内容，返回 (行号, 问题描述)，不返回凭证内容"""
    findings = []
    for line_number, line in enumerate(text.splitlines(), 1):
        for reason, pattern in _PATTERNS:
            match = pattern.search(line)
            if match and not _is_placeholder(match):
                findings.append((line_number, reason))
    return findings


def scan_path(path: str, text: str) -> list[tuple[int, str]]:
    """扫描单一路径及其文本内容"""
    reason = forbidden_path_reason(path)
    if reason:
        return [(0, reason)]
    return scan_text(text)


def _git(args: list[str], cwd: Path = ROOT) -> bytes:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    ).stdout


def _decode(data: bytes) -> str | None:
    if b"\0" in data:
        return None
    return data.decode("utf-8", errors="ignore")


def scan_staged(cwd: Path = ROOT) -> list[str]:
    """扫描暂存区新增或修改的文件"""
    output = _git(
        ["diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z"],
        cwd=cwd,
    )
    findings = []
    for raw_path in output.split(b"\0"):
        if not raw_path:
            continue
        path = raw_path.decode("utf-8", errors="ignore")
        for line_number, reason in scan_path(path, ""):
            findings.append(_format(path, line_number, reason))
        if forbidden_path_reason(path):
            continue
        try:
            staged = _git(["show", f":{path}"], cwd=cwd)
        except subprocess.CalledProcessError:
            continue
        text = _decode(staged)
        if text is None:
            continue
        for line_number, reason in scan_text(text):
            findings.append(_format(path, line_number, reason))
    return findings


def scan_tracked(cwd: Path = ROOT) -> list[str]:
    """扫描当前所有已跟踪文件"""
    output = _git(["ls-files", "-z"], cwd=cwd)
    findings = []
    for raw_path in output.split(b"\0"):
        if not raw_path:
            continue
        path = raw_path.decode("utf-8", errors="ignore")
        for line_number, reason in scan_path(path, ""):
            findings.append(_format(path, line_number, reason))
        full_path = Path(cwd) / path
        if forbidden_path_reason(path) or not full_path.is_file():
            continue
        try:
            text = _decode(full_path.read_bytes())
        except OSError:
            continue
        if text is None:
            continue
        for line_number, reason in scan_text(text):
            findings.append(_format(path, line_number, reason))
    return findings


def _format(path: str, line_number: int, reason: str) -> str:
    location = f"{path}:{line_number}" if line_number else path
    return f"{location}: {reason}"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="阻止将 Cookie、Server酱密钥或运行数据库提交到 Git"
    )
    parser.add_argument(
        "--staged", action="store_true", help="只检查暂存区（pre-commit 使用）"
    )
    parser.add_argument(
        "--tracked", action="store_true", help="检查所有已跟踪文件（CI 使用）"
    )
    args = parser.parse_args(argv)
    findings = scan_staged() if args.staged else scan_tracked()
    if findings:
        print("检测到可能泄露凭据的文件，已阻止提交：")
        for item in findings:
            print(f"  - {sanitize_text(item, limit=200)}")
        print("请只提交 config.py.example 占位模板，真实凭据放入被忽略的 config.py 或 data/。")
        return 1
    print("凭据检查通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
