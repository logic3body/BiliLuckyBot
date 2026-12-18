import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import fetch
from bilibili_lottery.locking import AlreadyRunningError, run_lock
from bilibili_lottery.utils import (
    atomic_write_json,
    save_crawled_ids,
    save_participated,
)


class AtomicWriteTests(unittest.TestCase):
    def test_writes_json_and_creates_parent_dirs(self):
        with TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "nested" / "data.json"
            atomic_write_json(path, {"ids": ["1", "2"]})

            self.assertEqual(
                json.loads(path.read_text(encoding="utf-8")),
                {"ids": ["1", "2"]},
            )
            self.assertEqual(
                [p.name for p in path.parent.glob("*.tmp")],
                [],
            )

    def test_failed_write_keeps_old_file_and_cleans_temp(self):
        with TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "data.json"
            atomic_write_json(path, {"version": 1})

            with patch(
                "bilibili_lottery.utils.json.dump",
                side_effect=RuntimeError("disk full"),
            ):
                with self.assertRaisesRegex(RuntimeError, "disk full"):
                    atomic_write_json(path, {"version": 2})

            self.assertEqual(
                json.loads(path.read_text(encoding="utf-8")),
                {"version": 1},
            )
            self.assertEqual(
                [p.name for p in path.parent.iterdir() if p.name.endswith(".tmp")],
                [],
            )

    def test_save_helpers_use_valid_json(self):
        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            crawled = root / "crawled.json"
            participated = root / "participated.json"
            save_crawled_ids(["1", "2", "3"], crawled, max_count=2)
            save_participated({"4", "5"}, participated)

            self.assertEqual(
                json.loads(crawled.read_text(encoding="utf-8")),
                {"ids": ["2", "3"]},
            )
            self.assertEqual(
                set(json.loads(participated.read_text(encoding="utf-8"))["ids"]),
                {"4", "5"},
            )


class RunLockTests(unittest.TestCase):
    def test_exclusive_lock_and_release(self):
        with TemporaryDirectory() as tmpdir:
            lock_path = Path(tmpdir) / "run.lock"
            with run_lock(lock_path):
                self.assertEqual(
                    lock_path.read_text(encoding="utf-8").strip(),
                    str(os.getpid()),
                )
                with self.assertRaisesRegex(
                    AlreadyRunningError, str(os.getpid())
                ):
                    with run_lock(lock_path):
                        pass

            self.assertEqual(lock_path.read_text(encoding="utf-8"), "")
            with run_lock(lock_path):
                pass

    def test_lock_released_after_exception(self):
        with TemporaryDirectory() as tmpdir:
            lock_path = Path(tmpdir) / "run.lock"
            with self.assertRaisesRegex(RuntimeError, "boom"):
                with run_lock(lock_path):
                    raise RuntimeError("boom")

            with run_lock(lock_path):
                pass


class CliLockTests(unittest.TestCase):
    def test_main_dispatches_under_lock(self):
        with TemporaryDirectory() as tmpdir:
            lock_path = Path(tmpdir) / "run.lock"
            with (
                patch(
                    "fetch.run_lock",
                    new=lambda: run_lock(lock_path),
                ),
                patch.object(fetch.sys, "argv", ["fetch.py", "run"]),
                patch("fetch._dispatch") as mock_dispatch,
            ):
                fetch.main()

            mock_dispatch.assert_called_once_with("run")
            self.assertEqual(lock_path.read_text(encoding="utf-8"), "")

    def test_main_skips_when_lock_is_held(self):
        with TemporaryDirectory() as tmpdir:
            lock_path = Path(tmpdir) / "run.lock"
            with run_lock(lock_path):
                with (
                    patch(
                        "fetch.run_lock",
                        new=lambda: run_lock(lock_path),
                    ),
                    patch.object(fetch.sys, "argv", ["fetch.py", "run"]),
                    patch("fetch._dispatch") as mock_dispatch,
                    patch("builtins.print") as mock_print,
                ):
                    fetch.main()

            mock_dispatch.assert_not_called()
            self.assertTrue(
                any("跳过" in str(call) for call in mock_print.call_args_list)
            )


if __name__ == "__main__":
    unittest.main()
