import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class DeploymentPathsTests(unittest.TestCase):
    def test_data_dir_env_redirects_runtime_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ)
            env["BILI_LOTTERY_DATA_DIR"] = tmp
            code = (
                "from bilibili_lottery import paths\n"
                "print(paths.STATE_DB_FILE)\n"
                "print(paths.CREDENTIAL_FILE)\n"
                "print(paths.CONFIG_FILE)\n"
                "print(paths.DYNAMICS_DIR)\n"
            )
            result = subprocess.run(
                [sys.executable, "-c", code],
                cwd=PROJECT_ROOT,
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            lines = result.stdout.strip().splitlines()
            self.assertEqual(
                lines,
                [
                    str(Path(tmp) / "state.db"),
                    str(Path(tmp) / "credential.json"),
                    str(Path(tmp) / "config.py"),
                    str(Path(tmp) / "dynamics"),
                ],
            )

    def test_behavior_database_uses_data_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ)
            env["BILI_LOTTERY_DATA_DIR"] = tmp
            code = (
                "from bilibili_lottery import paths\n"
                "print(paths.BEHAVIOR_DB_FILE)\n"
            )
            result = subprocess.run(
                [sys.executable, "-c", code],
                cwd=PROJECT_ROOT,
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(
                result.stdout.strip(),
                str(Path(tmp) / "behavior.db"),
            )

    def test_compose_passes_behavior_dry_run(self):
        compose = (PROJECT_ROOT / "docker-compose.yml").read_text(
            encoding="utf-8"
        )
        self.assertIn("BILI_BEHAVIOR_DRY_RUN", compose)
        self.assertIn("./data:/app/data", compose)

    def test_config_loaded_from_data_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "config.py"
            config_path.write_text("TARGET_UID = 123456\n", encoding="utf-8")
            env = dict(os.environ)
            env["BILI_LOTTERY_DATA_DIR"] = tmp
            code = (
                "from bilibili_lottery.config_loader import load_config\n"
                "config = load_config()\n"
                "print(config.TARGET_UID)\n"
                "print(config.__file__)\n"
            )
            result = subprocess.run(
                [sys.executable, "-c", code],
                cwd=PROJECT_ROOT,
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(
                result.stdout.strip().splitlines(),
                ["123456", str(config_path)],
            )

    def test_default_data_root_prefers_existing_data_dir(self):
        from bilibili_lottery.paths import resolve_data_root

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            self.assertEqual(resolve_data_root(project, {}), project.resolve())
            data_dir = project / "data"
            data_dir.mkdir()
            (data_dir / "config.py").write_text("", encoding="utf-8")
            self.assertEqual(
                resolve_data_root(project, {}), data_dir.resolve()
            )
            explicit = Path(tmp) / "custom"
            self.assertEqual(
                resolve_data_root(
                    project, {"BILI_LOTTERY_DATA_DIR": str(explicit)}
                ),
                explicit.resolve(),
            )

    def test_compose_has_log_rotation(self):
        compose = (PROJECT_ROOT / "docker-compose.yml").read_text(
            encoding="utf-8"
        )
        self.assertIn("logging:", compose)
        self.assertIn('max-size: "10m"', compose)
        self.assertIn('max-file: "3"', compose)


if __name__ == "__main__":
    unittest.main()
