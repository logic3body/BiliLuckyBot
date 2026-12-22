import contextlib
import io
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bilibili_lottery import secret_guard

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class SecretGuardPathTests(unittest.TestCase):
    def test_blocks_sensitive_runtime_paths(self):
        blocked = [
            "credential.json",
            "./credential.json",
            "nested/config.py",
            "state.db",
            "state.db-wal",
            "behavior.db-shm",
            "foo.imported",
            "data/config.py",
            "data/anything.txt",
        ]
        for path in blocked:
            with self.subTest(path=path):
                self.assertIsNotNone(secret_guard.forbidden_path_reason(path))

    def test_allows_safe_paths(self):
        allowed = [
            "config.py.example",
            "bilibili_lottery/secret_guard.py",
            "README.md",
            "tests/test_secret_guard.py",
        ]
        for path in allowed:
            with self.subTest(path=path):
                self.assertIsNone(secret_guard.forbidden_path_reason(path))


class SecretGuardContentTests(unittest.TestCase):
    def test_detects_common_credentials_without_echoing_values(self):
        sessdata = "SESS" + "DATA=" + "a" * 40
        bili_jct = "bili_" + "jct=" + "b" * 30
        refresh = "ac_time_" + "value=" + "c" * 30
        sct = "SCT" + "123" + "T" + "d" * 12
        text = "\n".join([sessdata, bili_jct, refresh, sct])

        findings = secret_guard.scan_text(text)

        self.assertEqual(len(findings), 4)
        reasons = " ".join(reason for _, reason in findings)
        for value in (sessdata, bili_jct, refresh, sct):
            self.assertNotIn(value, reasons)

    def test_detects_json_style_credentials(self):
        key = "sess" + "data"
        line = '"' + key + '": "' + "e" * 40 + '"'

        findings = secret_guard.scan_text(line)

        self.assertEqual(len(findings), 1)
        self.assertNotIn("e" * 20, findings[0][1])

    def test_ignores_placeholder_configuration(self):
        line = '"ac_time_value": "your_refresh_token_here"'

        self.assertEqual(secret_guard.scan_text(line), [])

    def test_example_config_passes_scan(self):
        path = PROJECT_ROOT / "config.py.example"
        findings = secret_guard.scan_path(
            "config.py.example",
            path.read_text(encoding="utf-8"),
        )

        self.assertEqual(findings, [])


class SecretGuardGitTests(unittest.TestCase):
    def _git(self, cwd, *args):
        subprocess.run(
            ["git", *args],
            cwd=cwd,
            check=True,
            capture_output=True,
        )

    def test_scan_staged_and_tracked_in_temporary_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._git(repo, "init", "-q")
            (repo / "notes.txt").write_text("普通文本\n", encoding="utf-8")
            self._git(repo, "add", "notes.txt")
            self.assertEqual(secret_guard.scan_staged(cwd=repo), [])
            self.assertEqual(secret_guard.scan_tracked(cwd=repo), [])

            sessdata = "SESS" + "DATA=" + "g" * 40
            (repo / "notes.txt").write_text(
                "cookie: " + sessdata + "\n",
                encoding="utf-8",
            )
            (repo / "credential.json").write_text("{}", encoding="utf-8")
            self._git(repo, "add", "notes.txt", "credential.json")

            staged = secret_guard.scan_staged(cwd=repo)
            tracked = secret_guard.scan_tracked(cwd=repo)
            self.assertTrue(any("notes.txt:1" in item for item in staged))
            self.assertTrue(any("credential.json" in item for item in staged))
            self.assertTrue(any("notes.txt:1" in item for item in tracked))
            self.assertTrue(any("credential.json" in item for item in tracked))


class SecretGuardCliTests(unittest.TestCase):
    def test_main_returns_failure_and_lists_findings(self):
        with patch.object(
            secret_guard,
            "scan_tracked",
            return_value=["credential.json: 禁止提交凭据/运行数据文件"],
        ):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = secret_guard.main(["--tracked"])

        self.assertEqual(code, 1)
        self.assertIn("credential.json", output.getvalue())


if __name__ == "__main__":
    unittest.main()
