import io
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import fetch
from bilibili_lottery.sources import LotteryCandidate, SourceFetchResult
from bilibili_lottery.state import StateStore


def _feed_item(dyn_id):
    return {
        "id_str": str(dyn_id),
        "modules": {
            "module_author": {"mid": 10, "name": "汇总号"},
            "module_dynamic": {"desc": {"rich_text_nodes": []}},
        },
    }


class CmdRunFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_run_records_source_and_processes_candidate_queue(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "state.db")
            config = SimpleNamespace(
                TARGET_UID=1,
                TARGET_UIDS=[],
                FLAT_FORWARD_UIDS=[1],
                MAX_DYNAMIC_AGE_HOURS=168,
                MAX_DYNAMICS_TO_PROCESS=10,
            )
            candidate = LotteryCandidate(
                dyn_id="200",
                kind="forward",
                author_uid=42,
                name="抽奖",
                url="https://t.bilibili.com/200",
                origin_dyn_id="100",
            )
            source = Mock()
            source.fetch = AsyncMock(
                return_value=SourceFetchResult(
                    candidates=[candidate],
                    raw_dynamics=[_feed_item("100")],
                    next_cursor="100",
                )
            )
            participate = AsyncMock(return_value={"repost": True})
            try:
                with (
                    patch("fetch.load_config", return_value=config),
                    patch("fetch.clean_old_logs"),
                    patch(
                        "fetch.ensure_credential",
                        new=AsyncMock(return_value=object()),
                    ),
                    patch("fetch.BiliClient", return_value=Mock()),
                    patch("fetch._get_state", return_value=store),
                    patch("fetch.TargetAccountSource", return_value=source),
                    patch("fetch.atomic_write_json"),
                    patch("fetch.classify_dynamics", return_value={}),
                    patch("fetch.log_action"),
                    patch(
                        "fetch.get_dynamic_detail_with_timestamp",
                        new=AsyncMock(
                            return_value=("关注并转发抽奖", 42, int(time.time()))
                        ),
                    ),
                    patch(
                        "fetch.parse_forward_requirements",
                        return_value={"repost": True},
                    ),
                    patch(
                        "fetch.participate_forward_lottery",
                        new=participate,
                    ),
                    patch("fetch.asyncio.sleep", new=AsyncMock()),
                    redirect_stdout(io.StringIO()),
                ):
                    await fetch.cmd_run()

                participate.assert_awaited_once()
                self.assertFalse(store.should_process("200"))
                self.assertEqual(store.pending_candidates(), [])
                self.assertEqual(store.get_cursor("target:1"), "100")
                self.assertIn("100", store.processed_source_dynamic_ids(1))
            finally:
                store.close()

    async def test_run_skips_unsupported_candidate_kind(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "state.db")
            store.record_candidates(
                [
                    {
                        "dyn_id": "301",
                        "kind": "charge",
                        "url": "https://t.bilibili.com/301",
                    }
                ],
                source_uid=1,
            )
            config = SimpleNamespace(
                TARGET_UID=1,
                TARGET_UIDS=[],
                FLAT_FORWARD_UIDS=[1],
                MAX_DYNAMIC_AGE_HOURS=168,
                MAX_DYNAMICS_TO_PROCESS=10,
            )
            source = Mock()
            source.fetch = AsyncMock(
                return_value=SourceFetchResult(candidates=[], raw_dynamics=[])
            )
            try:
                with (
                    patch("fetch.load_config", return_value=config),
                    patch("fetch.clean_old_logs"),
                    patch(
                        "fetch.ensure_credential",
                        new=AsyncMock(return_value=object()),
                    ),
                    patch("fetch.BiliClient", return_value=Mock()),
                    patch("fetch._get_state", return_value=store),
                    patch("fetch.TargetAccountSource", return_value=source),
                    patch("fetch.atomic_write_json"),
                    patch("fetch.classify_dynamics", return_value={}),
                    patch("fetch.log_action"),
                    patch("fetch.asyncio.sleep", new=AsyncMock()),
                    redirect_stdout(io.StringIO()),
                ):
                    await fetch.cmd_run()

                self.assertEqual(store.pending_candidates(), [])
                record = store.get("301")
                self.assertEqual(record["status"], "skipped")
                self.assertIn("不支持的抽奖类型", record["last_error"])
            finally:
                store.close()

    async def test_run_does_not_advance_cursor_when_source_extraction_failed(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "state.db")
            config = SimpleNamespace(
                TARGET_UID=1,
                TARGET_UIDS=[],
                FLAT_FORWARD_UIDS=[1],
                MAX_DYNAMIC_AGE_HOURS=168,
                MAX_DYNAMICS_TO_PROCESS=10,
            )
            source = Mock()
            source.fetch = AsyncMock(
                return_value=SourceFetchResult(
                    candidates=[],
                    raw_dynamics=[_feed_item("100")],
                    next_cursor="100",
                    failed_source_ids=["100"],
                )
            )
            try:
                with (
                    patch("fetch.load_config", return_value=config),
                    patch("fetch.clean_old_logs"),
                    patch(
                        "fetch.ensure_credential",
                        new=AsyncMock(return_value=object()),
                    ),
                    patch("fetch.BiliClient", return_value=Mock()),
                    patch("fetch._get_state", return_value=store),
                    patch("fetch.TargetAccountSource", return_value=source),
                    patch("fetch.atomic_write_json"),
                    patch("fetch.classify_dynamics", return_value={}),
                    patch("fetch.log_action"),
                    patch("fetch.asyncio.sleep", new=AsyncMock()),
                    redirect_stdout(io.StringIO()),
                ):
                    await fetch.cmd_run()

                self.assertIsNone(store.get_cursor("target:1"))
                self.assertEqual(store.processed_source_dynamic_ids(1), set())
            finally:
                store.close()

    async def test_run_respects_budget_and_keeps_remaining_pending(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "state.db")
            store.record_candidates(
                [
                    {
                        "dyn_id": "201",
                        "url": "https://t.bilibili.com/201",
                    },
                    {
                        "dyn_id": "202",
                        "url": "https://t.bilibili.com/202",
                    },
                ],
                source_uid=1,
            )
            config = SimpleNamespace(
                TARGET_UID=1,
                TARGET_UIDS=[],
                FLAT_FORWARD_UIDS=[1],
                MAX_DYNAMIC_AGE_HOURS=168,
                MAX_DYNAMICS_TO_PROCESS=1,
            )
            source = Mock()
            source.fetch = AsyncMock(
                return_value=SourceFetchResult(candidates=[], raw_dynamics=[])
            )
            try:
                with (
                    patch("fetch.load_config", return_value=config),
                    patch("fetch.clean_old_logs"),
                    patch(
                        "fetch.ensure_credential",
                        new=AsyncMock(return_value=object()),
                    ),
                    patch("fetch.BiliClient", return_value=Mock()),
                    patch("fetch._get_state", return_value=store),
                    patch("fetch.TargetAccountSource", return_value=source),
                    patch("fetch.atomic_write_json"),
                    patch("fetch.classify_dynamics", return_value={}),
                    patch("fetch.log_action"),
                    patch(
                        "fetch.get_dynamic_detail_with_timestamp",
                        new=AsyncMock(
                            return_value=("转发抽奖", 42, int(time.time()))
                        ),
                    ),
                    patch(
                        "fetch.parse_forward_requirements",
                        return_value={"repost": True},
                    ),
                    patch(
                        "fetch.participate_forward_lottery",
                        new=AsyncMock(return_value={"repost": True}),
                    ),
                    patch("fetch.asyncio.sleep", new=AsyncMock()),
                    redirect_stdout(io.StringIO()),
                ):
                    await fetch.cmd_run()

                pending = store.pending_candidates()
                self.assertEqual([row["dyn_id"] for row in pending], ["201"])
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
