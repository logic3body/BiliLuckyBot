import contextlib
import io
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bilibili_lottery import maintenance


class MaintenanceTests(unittest.TestCase):
    def test_maintain_sqlite_vacuums_and_reports_sizes(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "state.db"
            conn = sqlite3.connect(path)
            conn.execute("CREATE TABLE items (payload TEXT)")
            conn.execute("INSERT INTO items VALUES (?)", ("x" * 100000,))
            conn.commit()
            conn.execute("DELETE FROM items")
            conn.commit()
            conn.close()

            result = maintenance.maintain_sqlite(path)
            self.assertFalse(result["skipped"])
            self.assertLessEqual(result["before_bytes"], result["after_bytes"] + 200000)
            self.assertTrue(path.exists())

    def test_maintain_sqlite_skips_missing_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            result = maintenance.maintain_sqlite(Path(tmpdir) / "missing.db")
        self.assertTrue(result["skipped"])

    def test_cmd_maintenance_runs_all_steps(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            db_path = root / "state.db"
            conn = sqlite3.connect(db_path)
            conn.execute("CREATE TABLE t (x TEXT)")
            conn.commit()
            conn.close()
            with (
                patch.object(maintenance, "clean_old_logs", return_value=3),
                patch.object(maintenance, "STATE_DB_FILE", db_path),
                patch.object(
                    maintenance, "BEHAVIOR_DB_FILE", root / "behavior.db"
                ),
            ):
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    code = maintenance.cmd_maintenance()
        text = output.getvalue()
        self.assertEqual(code, 0)
        self.assertIn("已清理旧日志: 3 个", text)
        self.assertIn("数据库压缩: state.db", text)


if __name__ == "__main__":
    unittest.main()
