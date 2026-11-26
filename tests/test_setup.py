import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from dotenv import dotenv_values

from setup_server import create_setup_app, setup_state


VALID_TOKEN = "123456789:abcdefghijklmnopqrstuvwxyz_ABCDE"


class SetupServerTests(unittest.TestCase):
    def make_client(self, root: Path) -> tuple[TestClient, Path]:
        env_path = root / ".env"
        html_path = root / "setup.html"
        html_path.write_text("<html>setup</html>", encoding="utf-8")
        app = create_setup_app(env_path, html_path)
        return TestClient(
            app,
            base_url="http://127.0.0.1",
            client=("127.0.0.1", 50000),
        ), env_path

    def csrf(self, client: TestClient) -> str:
        response = client.get("/api/setup/state")
        self.assertEqual(response.status_code, 200)
        return response.json()["csrf_token"]

    def test_setup_rejects_non_loopback_clients(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            env_path = root / ".env"
            html_path = root / "setup.html"
            html_path.write_text("setup", encoding="utf-8")
            app = create_setup_app(env_path, html_path)
            with TestClient(
                app,
                base_url="http://127.0.0.1",
                client=("203.0.113.10", 50000),
            ) as client:
                response = client.get("/api/setup/state")
            self.assertEqual(response.status_code, 403)
            self.assertEqual(response.json(), {"error": "loopback_only"})

    def test_state_never_returns_secret_values(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            env_path = root / ".env"
            env_path.write_text(
                "\n".join(
                    (
                        f"BOT_TOKEN={VALID_TOKEN}",
                        "ADMIN_USER_IDS=8225577518,42",
                        "TARGET_CHAT_ID=-1003752294858",
                        "DASHBOARD_PASSWORD=private-password",
                        "DASHBOARD_SESSION_SECRET=private-session-secret",
                    )
                ),
                encoding="utf-8",
            )
            html_path = root / "setup.html"
            html_path.write_text("setup", encoding="utf-8")
            app = create_setup_app(env_path, html_path)
            with TestClient(
                app,
                base_url="http://127.0.0.1",
                client=("127.0.0.1", 50000),
            ) as client:
                response = client.get("/api/setup/state")
            self.assertEqual(response.status_code, 200)
            payload = response.json()
            serialized = response.text
            self.assertNotIn(VALID_TOKEN, serialized)
            self.assertNotIn("private-password", serialized)
            self.assertNotIn("private-session-secret", serialized)
            self.assertTrue(payload["configured"])
            self.assertEqual(payload["admin_user_ids"], [8225577518, 42])
            self.assertEqual(payload["target_chat_id"], -1003752294858)

    def test_save_requires_csrf_and_validates_before_writing(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            client, env_path = self.make_client(root)
            with client:
                original = env_path.read_text(encoding="utf-8")
                response = client.post(
                    "/api/setup/save",
                    json={
                        "bot_token": VALID_TOKEN,
                        "admin_user_ids": "8225577518",
                        "target_chat_id": "",
                        "dashboard_password": "password",
                    },
                )
                self.assertEqual(response.status_code, 403)
                self.assertEqual(env_path.read_text(encoding="utf-8"), original)

                csrf = self.csrf(client)
                response = client.post(
                    "/api/setup/save",
                    headers={"X-Setup-Token": csrf},
                    json={
                        "bot_token": "bad-token",
                        "admin_user_ids": "8225577518",
                        "target_chat_id": "",
                        "dashboard_password": "password",
                    },
                )
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.json()["field"], "bot_token")
                self.assertEqual(env_path.read_text(encoding="utf-8"), original)

                response = client.post(
                    "/api/setup/save",
                    headers={
                        "X-Setup-Token": csrf,
                        "Origin": "https://attacker.example",
                    },
                    json={
                        "bot_token": VALID_TOKEN,
                        "admin_user_ids": "8225577518",
                        "target_chat_id": "",
                        "dashboard_password": "password",
                    },
                )
                self.assertEqual(response.status_code, 403)
                self.assertEqual(response.json(), {"error": "invalid_origin"})
                self.assertEqual(env_path.read_text(encoding="utf-8"), original)

    def test_dns_rebinding_host_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            client, _ = self.make_client(root)
            with client:
                response = client.get(
                    "/api/setup/state", headers={"Host": "attacker.example"}
                )
            self.assertEqual(response.status_code, 400)

    def test_setup_home_and_health_are_loopback_only_and_not_cached(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            client, _ = self.make_client(root)
            with client:
                home = client.get("/")
                health = client.get("/healthz")
            self.assertEqual(home.status_code, 200)
            self.assertIn("setup", home.text)
            self.assertEqual(home.headers["cache-control"], "no-store")
            self.assertEqual(home.headers["x-frame-options"], "DENY")
            self.assertEqual(
                health.json(),
                {"status": "setup", "service": "unknowcornbot-setup"},
            )

    def test_save_is_atomic_preserves_unknown_keys_and_generates_secret(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            client, env_path = self.make_client(root)
            env_path.write_text(
                "# keep this comment\nUNKNOWN_OPTION=keep-me\nBOT_TOKEN=old\n",
                encoding="utf-8",
            )
            with client:
                csrf = self.csrf(client)
                response = client.post(
                    "/api/setup/save",
                    headers={"X-Setup-Token": csrf},
                    json={
                        "bot_token": VALID_TOKEN,
                        "admin_user_ids": "8225577518, 42,8225577518",
                        "target_chat_id": "-1003752294858",
                        "dashboard_password": "a local password # 1",
                    },
                )
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.json()["configured"])
            text = env_path.read_text(encoding="utf-8")
            values = dotenv_values(env_path, interpolate=False)
            self.assertIn("# keep this comment", text)
            self.assertEqual(values["UNKNOWN_OPTION"], "keep-me")
            self.assertEqual(values["BOT_TOKEN"], VALID_TOKEN)
            self.assertEqual(values["ADMIN_USER_IDS"], "8225577518,42")
            self.assertEqual(values["TARGET_CHAT_ID"], "-1003752294858")
            self.assertEqual(values["DASHBOARD_PASSWORD"], "a local password # 1")
            self.assertGreaterEqual(len(values["DASHBOARD_SESSION_SECRET"]), 48)
            self.assertFalse(list(root.glob(".*.tmp")))

    def test_blank_secret_inputs_keep_existing_values(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            client, env_path = self.make_client(root)
            env_path.write_text(
                "\n".join(
                    (
                        f"BOT_TOKEN={VALID_TOKEN}",
                        "ADMIN_USER_IDS=8225577518",
                        "TARGET_CHAT_ID=-1001",
                        'DASHBOARD_PASSWORD="existing password"',
                        "DASHBOARD_SESSION_SECRET=existing-secret",
                    )
                )
                + "\n",
                encoding="utf-8",
            )
            with client:
                csrf = self.csrf(client)
                response = client.post(
                    "/api/setup/save",
                    headers={"X-Setup-Token": csrf},
                    json={
                        "bot_token": "",
                        "admin_user_ids": "8225577518",
                        "target_chat_id": "",
                        "dashboard_password": "",
                    },
                )
            self.assertEqual(response.status_code, 200)
            values = dotenv_values(env_path, interpolate=False)
            self.assertEqual(values["BOT_TOKEN"], VALID_TOKEN)
            self.assertEqual(values["DASHBOARD_PASSWORD"], "existing password")
            self.assertEqual(values["DASHBOARD_SESSION_SECRET"], "existing-secret")
            self.assertEqual(values["TARGET_CHAT_ID"], "")
            self.assertTrue(setup_state(env_path)["configured"])

    def test_partial_save_retains_unfilled_fields_and_reports_incomplete(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            client, env_path = self.make_client(root)
            original = (
                f"BOT_TOKEN={VALID_TOKEN}\n"
                "ADMIN_USER_IDS=123456789\n"
                "TARGET_CHAT_ID=\n"
                "DASHBOARD_PASSWORD=\n"
            )
            env_path.write_text(original, encoding="utf-8")
            with client:
                csrf = self.csrf(client)
                response = client.post(
                    "/api/setup/save",
                    headers={"X-Setup-Token": csrf},
                    json={
                        "bot_token": "",
                        "admin_user_ids": "",
                        "target_chat_id": "",
                        "dashboard_password": "",
                    },
                )
            self.assertEqual(response.status_code, 200)
            self.assertFalse(response.json()["configured"])
            self.assertTrue(response.json()["restart_required"])
            values = dotenv_values(env_path, interpolate=False)
            self.assertEqual(values["BOT_TOKEN"], VALID_TOKEN)
            self.assertEqual(values["ADMIN_USER_IDS"], "123456789")
            self.assertEqual(values["DASHBOARD_PASSWORD"], "")
            self.assertTrue(values["DASHBOARD_SESSION_SECRET"])
            self.assertFalse(setup_state(env_path)["configured"])


if __name__ == "__main__":
    unittest.main()
