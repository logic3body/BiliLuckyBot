import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bilibili_lottery import status, utils


class CredentialEnvTests(unittest.TestCase):
    def test_load_credential_from_env_json(self):
        payload = {"sessdata": "s", "bili_jct": "j", "buvid3": "b", "buvid4": "4"}
        with patch.dict(
            "os.environ", {"BILI_CREDENTIAL_JSON": json.dumps(payload)}, clear=False
        ):
            self.assertEqual(utils.load_credential(), payload)

    def test_load_credential_rejects_invalid_env_json(self):
        with patch.dict("os.environ", {"BILI_CREDENTIAL_JSON": "{bad"}, clear=False):
            with self.assertRaises(ValueError):
                utils.load_credential()

    def test_save_credential_skips_file_when_env_source(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "credential.json"
            with (
                patch.object(utils, "CREDENTIAL_FILE", path),
                patch.dict(
                    "os.environ",
                    {"BILI_CREDENTIAL_JSON": '{"sessdata":"s"}'},
                    clear=False,
                ),
            ):
                with contextlib.redirect_stdout(io.StringIO()):
                    result = utils.save_credential({"sessdata": "new"})
            self.assertIsNone(result)
            self.assertFalse(path.exists())

    def test_save_credential_explicit_path_ignores_env_guard(self):
        payload = {"sessdata": "new"}
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "credential.json"
            with patch.dict(
                "os.environ",
                {"BILI_CREDENTIAL_JSON": '{"sessdata":"s"}'},
                clear=False,
            ):
                utils.save_credential(payload, path)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), payload)

    def test_status_reports_env_credential_source(self):
        with patch.dict(
            "os.environ",
            {"BILI_CREDENTIAL_JSON": json.dumps({"ac_time_value": "token"})},
            clear=False,
        ):
            with contextlib.redirect_stdout(io.StringIO()) as output:
                status._credential_section()
        text = output.getvalue()
        self.assertIn("BILI_CREDENTIAL_JSON", text)
        self.assertIn("自动刷新: 可用", text)


if __name__ == "__main__":
    unittest.main()
