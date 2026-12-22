import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, MagicMock, patch

from bilibili_lottery.clean import cmd_clean


def _old(dyn_id: str, timestamp: int):
    return {
        "dynamic_id": dyn_id,
        "timestamp": timestamp,
        "content_summary": f"old {dyn_id}",
    }


class CleanCommandTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.checkpoint = Path(self.tmp.name) / "clean_checkpoint.json"

    async def _run_clean(self, fetch, delete, **kwargs):
        client = MagicMock()
        client.get_self_info = AsyncMock(
            return_value={"mid": 777, "name": "tester"}
        )
        kwargs.setdefault("checkpoint_file", self.checkpoint)
        with (
            patch("bilibili_lottery.clean.load_config", return_value=SimpleNamespace()),
            patch(
                "bilibili_lottery.clean.ensure_credential",
                new=AsyncMock(return_value=object()),
            ),
            patch("bilibili_lottery.clean.BiliClient", return_value=client),
            patch("bilibili_lottery.clean.fetch_own_dynamics", fetch),
            patch("bilibili_lottery.clean.delete_dynamic", delete),
            patch("bilibili_lottery.clean.asyncio.sleep", new=AsyncMock()),
            redirect_stdout(io.StringIO()),
        ):
            result = await cmd_clean(**kwargs)
        return result

    async def test_scans_once_and_deletes_all_in_batches(self):
        fetch = AsyncMock(
            return_value=[
                _old("101", 10),
                _old("102", 20),
                _old("103", 30),
                _old("104", 40),
            ]
        )
        delete = AsyncMock(return_value=True)

        result = await self._run_clean(
            fetch,
            delete,
            days=90,
            confirm=True,
            forwards_only=True,
            limit=2,
        )

        self.assertEqual(result, 0)
        self.assertEqual(fetch.await_count, 1)
        self.assertEqual(fetch.await_args.args[0], 777)
        self.assertEqual(fetch.await_args.kwargs["days"], 90)
        self.assertEqual(fetch.await_args.kwargs["page_delay"], 1.2)
        self.assertTrue(fetch.await_args.kwargs["forwards_only"])
        self.assertNotIn("limit", fetch.await_args.kwargs)
        self.assertEqual(
            [call.args[0] for call in delete.await_args_list],
            ["101", "102", "103", "104"],
        )
        self.assertFalse(self.checkpoint.exists())

    async def test_failure_stops_and_saves_checkpoint_then_resume(self):
        fetch = AsyncMock(
            return_value=[
                _old("101", 10),
                _old("102", 20),
                _old("103", 30),
            ]
        )
        delete = AsyncMock(side_effect=[True, RuntimeError("boom")])

        result = await self._run_clean(
            fetch,
            delete,
            days=90,
            confirm=True,
            forwards_only=True,
            limit=2,
        )

        self.assertEqual(result, 1)
        self.assertEqual(fetch.await_count, 1)
        self.assertEqual(delete.await_count, 2)
        saved = json.loads(self.checkpoint.read_text(encoding="utf-8"))
        self.assertEqual(
            [item["dynamic_id"] for item in saved["pending"]],
            ["102", "103"],
        )

        fetch_on_resume = AsyncMock(side_effect=AssertionError("不应重新扫描"))
        delete_on_resume = AsyncMock(return_value=True)

        resume_result = await self._run_clean(
            fetch_on_resume,
            delete_on_resume,
            days=90,
            confirm=True,
            forwards_only=True,
            limit=2,
        )

        self.assertEqual(resume_result, 0)
        fetch_on_resume.assert_not_awaited()
        self.assertEqual(
            [call.args[0] for call in delete_on_resume.await_args_list],
            ["102", "103"],
        )
        self.assertFalse(self.checkpoint.exists())

    async def test_preview_eof_cancels_without_deleting(self):
        fetch = AsyncMock(return_value=[_old("1", 10)])
        delete = AsyncMock(return_value=True)

        with patch("builtins.input", side_effect=EOFError):
            result = await self._run_clean(
                fetch,
                delete,
                days=90,
                confirm=False,
                forwards_only=True,
                limit=50,
            )

        self.assertEqual(result, 1)
        self.assertEqual(fetch.await_count, 1)
        delete.assert_not_awaited()
        self.assertFalse(self.checkpoint.exists())

    async def test_all_option_passes_non_forward_filter(self):
        fetch = AsyncMock(return_value=[_old("9", 10)])
        delete = AsyncMock(return_value=True)

        await self._run_clean(
            fetch,
            delete,
            days=30,
            confirm=True,
            forwards_only=False,
            limit=1,
        )

        self.assertEqual(fetch.await_count, 1)
        self.assertFalse(fetch.await_args.kwargs["forwards_only"])
        self.assertEqual(fetch.await_args.kwargs["days"], 30)
        delete.assert_awaited_once_with("9", ANY)
        self.assertFalse(self.checkpoint.exists())


if __name__ == "__main__":
    unittest.main()
