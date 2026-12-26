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

    def test_completed_actions_persist_across_connections(self):
        self.assertEqual(self.store.get_completed_actions("123"), set())
        self.store.mark_action_completed("123", "repost")
        self.store.mark_action_completed("123", "comment")
        self.assertEqual(
            self.store.get_completed_actions("123"),
            {"repost", "comment"},
        )

        self.store.close()
        reopened = StateStore(self.db_path)
        try:
            self.assertEqual(
                reopened.get_completed_actions("123"),
                {"repost", "comment"},
            )
        finally:
            reopened.close()
        self.store = StateStore(self.db_path)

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

    def test_source_cursor_persists_across_connections(self):
        self.assertIsNone(self.store.get_cursor("target:123"))
        self.store.set_cursor("target:123", "456")
        self.assertEqual(self.store.get_cursor("target:123"), "456")

        self.store.close()
        reopened = StateStore(self.db_path)
        try:
            self.assertEqual(reopened.get_cursor("target:123"), "456")
            reopened.set_cursor("target:123", "789")
            self.assertEqual(reopened.get_cursor("target:123"), "789")
        finally:
            reopened.close()
        self.store = StateStore(self.db_path)

    def test_source_dynamics_records_fetch_and_processed_time(self):
        self.assertEqual(
            self.store.record_source_dynamics(123, ["101", "102"]),
            2,
        )
        self.assertEqual(
            self.store.record_source_dynamics(123, ["102", "103"]),
            1,
        )
        self.assertEqual(self.store.processed_source_dynamic_ids(123), set())

        self.assertEqual(
            self.store.mark_source_dynamics_processed(["101", "102"]),
            2,
        )
        self.assertEqual(
            self.store.processed_source_dynamic_ids(123),
            {"101", "102"},
        )
        self.assertEqual(
            self.store.mark_source_dynamics_processed(["101"]),
            0,
        )

        self.store.close()
        reopened = StateStore(self.db_path)
        try:
            row = reopened._conn.execute(
                "SELECT fetched_at, processed_at FROM source_dynamics WHERE dyn_id = '101'"
            ).fetchone()
            self.assertTrue(row["fetched_at"])
            self.assertTrue(row["processed_at"])
            self.assertIsNone(
                reopened._conn.execute(
                    "SELECT processed_at FROM source_dynamics WHERE dyn_id = '103'"
                ).fetchone()["processed_at"]
            )
        finally:
            reopened.close()
        self.store = StateStore(self.db_path)

    def test_candidate_queue_records_and_orders_pending(self):
        from types import SimpleNamespace

        self.assertEqual(
            self.store.record_candidates(
                [
                    SimpleNamespace(
                        dyn_id="101",
                        kind="forward",
                        author_uid=12,
                        name="A",
                        url="https://t.bilibili.com/101",
                        origin_dyn_id="900",
                    ),
                    {
                        "dyn_id": "102",
                        "kind": "interact",
                        "url": "https://t.bilibili.com/102",
                    },
                ],
                source_uid=999,
            ),
            2,
        )
        self.assertEqual(
            self.store.record_candidates(
                [{"dyn_id": "101", "url": "https://t.bilibili.com/101"}],
                source_uid=999,
            ),
            0,
        )
        pending = self.store.pending_candidates()
        self.assertEqual([row["dyn_id"] for row in pending], ["102", "101"])
        self.assertEqual(pending[1]["source_uid"], "999")

        self.assertEqual(self.store.mark_candidates_processed(["102"]), 1)
        self.assertEqual(self.store.mark_candidates_processed(["102"]), 0)
        self.assertEqual(
            [row["dyn_id"] for row in self.store.pending_candidates()],
            ["101"],
        )

        self.store._conn.execute(
            "UPDATE candidate_dynamics SET fetched_at = '2000-01-01T00:00:00' "
            "WHERE dyn_id = '101'"
        )
        self.store._conn.commit()
        self.assertEqual(self.store.expire_pending_candidates(168), 1)
        self.assertEqual(self.store.pending_candidates(), [])

    def test_discovered_source_events_and_status(self):
        self.assertTrue(
            self.store.record_discovered_source(
                500,
                name="汇总号",
                source="follow",
                event_id="dyn1",
                sample_url="https://t.bilibili.com/1",
                flat=True,
            )
        )
        self.assertFalse(
            self.store.record_discovered_source(
                500,
                name="汇总号",
                source="follow",
                event_id="dyn1",
            )
        )
        self.assertTrue(
            self.store.record_discovered_source(
                500,
                name="汇总号",
                source="follow",
                event_id="dyn2",
            )
        )
        row = self.store.list_discovered_sources()[0]
        self.assertEqual(row["uid"], "500")
        self.assertEqual(row["hit_count"], 2)
        self.assertTrue(row["flat"])
        self.assertEqual(row["status"], "candidate")

        self.assertTrue(self.store.set_discovered_source_status("500", "enabled"))
        self.assertEqual(self.store.enabled_discovered_sources(), [(500, True)])
        self.assertEqual(
            self.store.list_discovered_sources("candidate"),
            [],
        )
        self.assertTrue(
            self.store.set_discovered_source_status("500", "ignored", flat=False)
        )
        self.assertEqual(self.store.enabled_discovered_sources(), [])
        with self.assertRaises(ValueError):
            self.store.set_discovered_source_status("500", "bad")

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
