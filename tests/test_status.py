import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bilibili_lottery import status
from bilibili_lottery.state import StateStore


class StatusSectionTests(unittest.TestCase):
    def test_credential_section_warns_on_loose_permissions(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "credential.json"
            path.write_text(
                json.dumps({"ac_time_value": "refresh-token"}),
                encoding="utf-8",
            )
            os.chmod(path, 0o644)
            with patch.object(status, "CREDENTIAL_FILE", path):
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    status._credential_section()
        text = output.getvalue()
        self.assertIn("自动刷新: 可用", text)
        self.assertIn("权限过宽", text)

    def test_state_section_shows_counts_and_recent_failure(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "state.db"
            with StateStore(db_path) as store:
                store.mark_participated("100")
                store.mark_failed("200", "timeout", action="forward")
            with (
                patch.object(status, "STATE_DB_FILE", db_path),
                patch.object(
                    status,
                    "PARTICIPATED_FILE",
                    Path(tmpdir) / "missing.json",
                ),
            ):
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    status._state_section()
        text = output.getvalue()
        self.assertIn("已参与: 1", text)
        self.assertIn("失败待重试: 1", text)
        self.assertIn("timeout", text)


if __name__ == "__main__":
    unittest.main()
