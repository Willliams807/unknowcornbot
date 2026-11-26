import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import launcher


class LauncherTests(unittest.TestCase):
    def test_parse_env_file_and_dashboard_port(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / ".env"
            path.write_text(
                '# ignored\nPORT="8123"\nBOT_TOKEN=abc:def\nEMPTY=\n',
                encoding="utf-8",
            )
            values = launcher.parse_env_file(path)
            self.assertEqual(values["BOT_TOKEN"], "abc:def")
            self.assertEqual(launcher.dashboard_port(values), 8123)
            self.assertEqual(launcher.dashboard_url(values), "http://127.0.0.1:8123/")
            self.assertEqual(launcher.dashboard_port({"PORT": "bad"}), 8000)
            self.assertEqual(launcher.dashboard_port({"PORT": "70000"}), 8000)

    def test_first_run_creates_env_and_enters_non_blocking_setup_mode(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with patch.object(launcher, "open_text_file") as open_file, patch.object(
                launcher, "show_message"
            ) as message:
                self.assertFalse(launcher.ensure_configuration(root, root))
            open_file.assert_not_called()
            message.assert_not_called()
            text = (root / ".env").read_text(encoding="utf-8")
            self.assertIn("PASTE_YOUR_EXISTING_BOTFATHER_TOKEN_HERE", text)
            self.assertNotIn("893887", text)
            secret = launcher.parse_env_file(root / ".env")["DASHBOARD_SESSION_SECRET"]
            self.assertGreaterEqual(len(secret), 48)

    def test_complete_configuration_is_ready_for_full_startup(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / ".env.example").write_text(launcher.ENV_TEMPLATE, encoding="utf-8")
            (root / ".env").write_text(
                launcher.ENV_TEMPLATE.replace(
                    "PASTE_YOUR_EXISTING_BOTFATHER_TOKEN_HERE",
                    "123456789:abcdefghijklmnopqrstuvwxyz_ABCDE",
                )
                .replace("ADMIN_USER_IDS=123456789", "ADMIN_USER_IDS=8225577518")
                .replace("DASHBOARD_PASSWORD=", "DASHBOARD_PASSWORD=local-password"),
                encoding="utf-8",
            )
            self.assertTrue(launcher.ensure_configuration(root, root))

    def test_ollama_candidates_cover_path_and_common_install_folder(self):
        environment = {
            "LOCALAPPDATA": r"C:\Users\Test\AppData\Local",
            "PROGRAMFILES": r"C:\Program Files",
        }
        with patch("launcher.shutil.which", return_value=r"D:\Tools\ollama.exe"):
            candidates = launcher.ollama_candidates(environment)
        self.assertEqual(candidates[0], Path(r"D:\Tools\ollama.exe"))
        self.assertIn(
            Path(r"C:\Users\Test\AppData\Local\Programs\Ollama\ollama.exe"),
            candidates,
        )

    def test_existing_config_requires_admin_and_dashboard_password(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / ".env.example").write_text(launcher.ENV_TEMPLATE, encoding="utf-8")
            (root / ".env").write_text(
                launcher.ENV_TEMPLATE.replace(
                    "PASTE_YOUR_EXISTING_BOTFATHER_TOKEN_HERE", "123:local-token"
                ),
                encoding="utf-8",
            )
            with patch.object(launcher, "open_text_file"), patch.object(
                launcher, "show_message"
            ):
                self.assertFalse(launcher.ensure_configuration(root, root))
            values = launcher.parse_env_file(root / ".env")
            self.assertTrue(values["DASHBOARD_SESSION_SECRET"])

    def test_start_ollama_reuses_running_service(self):
        with patch.object(launcher, "ollama_is_running", return_value=True), patch.object(
            launcher.subprocess, "Popen"
        ) as process:
            self.assertTrue(launcher.start_ollama(Path.cwd(), wait_seconds=0))
            process.assert_not_called()

    def test_dashboard_health_requires_product_identity(self):
        with patch.object(
            launcher,
            "json_health",
            return_value={"status": "ok", "service": "unknowcornbot"},
        ):
            self.assertTrue(launcher.dashboard_is_running("http://127.0.0.1:8000/"))
        with patch.object(launcher, "json_health", return_value={"status": "ok"}):
            self.assertFalse(launcher.dashboard_is_running("http://127.0.0.1:8000/"))
        with patch.object(
            launcher,
            "json_health",
            return_value={"status": "setup", "service": "unknowcornbot-setup"},
        ):
            self.assertTrue(launcher.dashboard_is_running("http://127.0.0.1:8000/"))


if __name__ == "__main__":
    unittest.main()
