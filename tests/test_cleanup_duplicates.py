import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from cleanup_duplicates import collect_duplicate_targets, delete_duplicates


class CollectDuplicateTargetsTests(unittest.IsolatedAsyncioTestCase):
    async def test_keeps_latest_repost_per_origin(self):
        fake_client = MagicMock()
        items = [
            {"dynamic_id": "101", "timestamp": 100, "origin_id": "900"},
            {"dynamic_id": "102", "timestamp": 200, "origin_id": "900"},
            {"dynamic_id": "103", "timestamp": 300, "origin_id": "900"},
            {"dynamic_id": "104", "timestamp": 150, "origin_id": "901"},
            {"dynamic_id": "105", "timestamp": 50, "origin_id": ""},
        ]
        fetch = AsyncMock(return_value=items)
        with patch("cleanup_duplicates.fetch_own_dynamics", fetch):
            targets = await collect_duplicate_targets(123, fake_client)

        self.assertEqual(targets, ["101", "102"])
        fetch.assert_awaited_once_with(
            123,
            fake_client,
            days=None,
            page_delay=1.2,
            forwards_only=True,
            include_origin=True,
        )

    async def test_ignores_forward_items_without_origin_id(self):
        items = [
            {"dynamic_id": "1", "timestamp": 10, "origin_id": ""},
            {"dynamic_id": "2", "timestamp": 20, "origin_id": ""},
        ]
        with patch(
            "cleanup_duplicates.fetch_own_dynamics",
            new=AsyncMock(return_value=items),
        ):
            targets = await collect_duplicate_targets(123, MagicMock())

        self.assertEqual(targets, [])


class DeleteDuplicatesTests(unittest.IsolatedAsyncioTestCase):
    async def test_non_interactive_without_confirm_cancels(self):
        delete = AsyncMock(return_value=True)
        with (
            patch("cleanup_duplicates.delete_dynamic", delete),
            patch("builtins.input", side_effect=EOFError),
        ):
            failed = await delete_duplicates(["1"], cred=None, confirm=False)

        self.assertEqual(failed, 1)
        delete.assert_not_awaited()

    async def test_deletes_all_batches_when_confirmed(self):
        delete = AsyncMock(return_value=True)
        with (
            patch("cleanup_duplicates.delete_dynamic", delete),
            patch("cleanup_duplicates.asyncio.sleep", new=AsyncMock()),
        ):
            failed = await delete_duplicates(
                [str(i) for i in range(105)],
                cred=None,
                confirm=True,
            )

        self.assertEqual(failed, 0)
        self.assertEqual(delete.await_count, 105)

    async def test_stops_after_first_failure(self):
        delete = AsyncMock(side_effect=[True, RuntimeError("boom"), True])
        with (
            patch("cleanup_duplicates.delete_dynamic", delete),
            patch("cleanup_duplicates.asyncio.sleep", new=AsyncMock()),
        ):
            failed = await delete_duplicates(["1", "2", "3"], cred=None, confirm=True)

        self.assertEqual(failed, 1)
        self.assertEqual(delete.await_count, 2)
