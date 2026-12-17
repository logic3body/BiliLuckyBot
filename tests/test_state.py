import json
import tempfile
import unittest
from pathlib import Path

from bilibili_lottery.state import (
    StateStore,
    STATUS_FAILED,
    STATUS_PARTICIPATED,
    STATUS_SKIPPED,
)


class StateStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "state.db"
        self.store = StateStore(self.db_path, max_attempts=3)

    def tearDown(self):
        self.store.close()
        self.tmpdir.cleanup()

    def test_new_dynamic_should_process(self):
        self.assertTrue(self.store.should_process("123"))
        self.assertNotIn("123", self.store.skip_ids())

    def test_mark_participated_skips_permanently(self):
        self.store.mark_participated("123", action="forward", author_uid=456, url="https://t.bilibili.com/123")
        self.assertFalse(self.store.should_process("123"))
        self.assertIn("123", self.store.skip_ids())

        record = self.store.get("123")
        self.assertEqual(record["status"], STATUS_PARTICIPATED)
        self.assertEqual(record["action"], "forward")
        self.assertEqual(record["author_uid"], "456")
        self.assertEqual(record["attempts"], 1)
        self.assertIsNone(record["last_error"])

    def test_failed_retries_until_max_attempts(self):
        self.store.mark_failed("123", "timeout", action="forward")
        self.assertTrue(self.store.should_process("123"))
        self.assertNotIn("123", self.store.skip_ids())
        record = self.store.get("123")
        self.assertEqual(record["status"], STATUS_FAILED)
        self.assertEqual(record["attempts"], 1)
        self.assertEqual(record["last_error"], "timeout")

        self.store.mark_failed("123", "timeout 2")
        self.assertTrue(self.store.should_process("123"))
        self.store.mark_failed("123", "timeout 3")
        self.assertFalse(self.store.should_process("123"))
        self.assertIn("123", self.store.skip_ids())
        self.assertEqual(self.store.get("123")["attempts"], 3)

    def test_failed_then_participated_clears_error(self):
        self.store.mark_failed("123", "timeout")
        self.store.mark_participated("123")
        record = self.store.get("123")
        self.assertEqual(record["status"], STATUS_PARTICIPATED)
        self.assertEqual(record["attempts"], 2)
        self.assertIsNone(record["last_error"])

    def test_mark_skipped(self):
        self.store.mark_skipped("123", "已过期")
        self.assertFalse(self.store.should_process("123"))
        self.assertIn("123", self.store.skip_ids())
        self.assertEqual(self.store.get("123")["last_error"], "已过期")

    def test_import_legacy_is_idempotent(self):
        legacy = Path(self.tmpdir.name) / "participated.json"
        with open(legacy, "w", encoding="utf-8") as f:
            json.dump({"ids": ["111", "222"]}, f)
        self.assertEqual(self.store.import_legacy(legacy), 2)
        self.assertEqual(self.store.import_legacy(legacy), 0)
        self.assertFalse(self.store.should_process("111"))
        self.assertFalse(self.store.should_process("222"))
        self.assertEqual(self.store.get("111")["action"], "legacy")

    def test_persistence_across_connections(self):
        self.store.mark_participated("123")
        self.store.close()
        reopened = StateStore(self.db_path)
        try:
            self.assertFalse(reopened.should_process("123"))
        finally:
            reopened.close()
        self.store = StateStore(self.db_path)


class StateStoreConcurrencyTests(unittest.TestCase):
    def test_two_connections_share_state(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "state.db"
            first = StateStore(db_path)
            second = StateStore(db_path)
            try:
                first.mark_failed("123", "err")
                self.assertTrue(second.should_process("123"))
                second.mark_participated("123")
                self.assertFalse(first.should_process("123"))
            finally:
                first.close()
                second.close()


if __name__ == "__main__":
    unittest.main()
