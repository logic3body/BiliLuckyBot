import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from bilibili_lottery.migrate import cmd_migrate
from bilibili_lottery.state import StateStore


class MigrateTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmpdir.name)
        self.db_path = self.root / "state.db"
        self.participated = self.root / "participated.json"
        self.crawled = self.root / "crawled_ids.json"
        self.participated.write_text(
            json.dumps({"ids": ["111", "222"]}), encoding="utf-8"
        )
        self.crawled.write_text(
            json.dumps({"ids": ["999"]}), encoding="utf-8"
        )
        self.store = StateStore(self.db_path)

    def tearDown(self):
        self.store.close()
        self.tmpdir.cleanup()

    def _run(self, confirm):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            code = cmd_migrate(
                confirm=confirm,
                store=self.store,
                participated_path=self.participated,
                crawled_path=self.crawled,
            )
        return code, output.getvalue()

    def test_preview_imports_without_archiving(self):
        code, output = self._run(confirm=False)
        self.assertEqual(code, 0)
        self.assertIn("新增导入 2 条", output)
        self.assertIn("新增导入 1 条", output)
        self.assertIn("预览模式", output)
        self.assertTrue(self.participated.exists())
        self.assertTrue(self.crawled.exists())
        self.assertIn("111", self.store.skip_ids())
        self.assertIn("999", self.store.crawled_ids())

    def test_confirm_archives_both_files(self):
        code, output = self._run(confirm=True)
        self.assertEqual(code, 0)
        self.assertIn("已归档为 participated.json.imported", output)
        self.assertIn("已归档为 crawled_ids.json.imported", output)
        self.assertFalse(self.participated.exists())
        self.assertFalse(self.crawled.exists())
        self.assertTrue((self.root / "participated.json.imported").exists())
        self.assertTrue((self.root / "crawled_ids.json.imported").exists())

    def test_invalid_json_is_not_archived(self):
        self.participated.write_text("not-json", encoding="utf-8")
        code, output = self._run(confirm=True)
        self.assertEqual(code, 0)
        self.assertIn("JSON 解析失败", output)
        self.assertTrue(self.participated.exists())

    def test_archive_avoids_overwriting_existing_backup(self):
        (self.root / "participated.json.imported").write_text(
            "old", encoding="utf-8"
        )
        self._run(confirm=True)
        self.assertTrue((self.root / "participated.json.imported").exists())
        backups = list(self.root.glob("participated.json.imported-*"))
        self.assertEqual(len(backups), 1)


if __name__ == "__main__":
    unittest.main()
