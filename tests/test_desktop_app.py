import tempfile
import unittest
import asyncio
import queue
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from desktop_app import BotService, LANGUAGES, T, initial_window_geometry, tr
from bot import on_message
from extensions import LocalOllamaProvider
from storage import SQLiteStore
from setup_server import save_setup_configuration, setup_state


class DesktopLocalizationTests(unittest.TestCase):
    def test_all_four_languages_have_the_same_complete_key_set(self):
        self.assertEqual(set(LANGUAGES), {"zh", "en", "ru", "fa"})
        english_keys = set(T["en"])
        self.assertGreater(len(english_keys), 80)
        for language, translations in T.items():
            with self.subTest(language=language):
                self.assertEqual(set(translations), english_keys)
                self.assertTrue(all(str(value).strip() for value in translations.values()))

    def test_persian_and_russian_are_native_script(self):
        self.assertIn("مرکز", tr("fa", "app_title"))
        self.assertIn("Центр", tr("ru", "app_title"))
        self.assertEqual(tr("unknown", "save"), "Save settings")

    def test_initial_window_geometry_stays_inside_desktop_work_area(self):
        work_areas = (
            (0, 0, 1536, 816),
            (0, 0, 1920, 1040),
            (120, 40, 1280, 720),
        )
        for work_area in work_areas:
            with self.subTest(work_area=work_area):
                width, height, x, y = initial_window_geometry(work_area)
                work_x, work_y, work_width, work_height = work_area
                self.assertGreaterEqual(x, work_x)
                self.assertGreaterEqual(y, work_y)
                self.assertLessEqual(x + width, work_x + work_width)
                self.assertLessEqual(y + height, work_y + work_height)


class DesktopSetupTests(unittest.TestCase):
    def test_trusted_desktop_setup_uses_the_same_validation_and_atomic_storage(self):
        with tempfile.TemporaryDirectory() as temp:
            env_path = Path(temp) / ".env"
            env_path.write_text(
                "DATABASE_PATH=data/bot.sqlite3\nTARGETS_FILE=data/targets.json\n",
                encoding="utf-8",
            )
            state = save_setup_configuration(
                env_path,
                {
                    "bot_token": "123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi",
                    "admin_user_ids": "42,84",
                    "target_chat_id": "-1001234567890",
                    "dashboard_password": "local-password",
                },
            )
            self.assertTrue(state["configured"])
            self.assertEqual(state["admin_user_ids"], [42, 84])
            self.assertTrue(setup_state(env_path)["fields"]["session_secret_configured"])
            text = env_path.read_text(encoding="utf-8")
            self.assertIn("DATABASE_PATH=data/bot.sqlite3", text)
            self.assertNotIn("PASTE_YOUR", text)


class DesktopDeliveryIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def check_desktop_delivery(self, extra_reply: bool):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            store = SQLiteStore(root / "bot.sqlite3", root / "missing.json", -1001)
            store.add_llm_target(55, "User")
            store.update_llm_settings(
                True, "http://127.0.0.1:11434/api/chat", "model", "reply briefly",
                0, 200, trigger_mode="targets_only",
            )
            if extra_reply:
                for index in range(9):
                    key = f"llm:-1001:{index}"
                    store.claim_llm_reply_source(key)
                    store.complete_llm_reply_source(key)
            sent_texts = []

            async def send_message(**kwargs):
                sent_texts.append(kwargs["text"])
                return SimpleNamespace(message_id=100 + len(sent_texts))

            bot = SimpleNamespace(
                id=99, username="UnknowCornbot", send_message=AsyncMock(side_effect=send_message)
            )
            app = SimpleNamespace(bot=bot, bot_data={"store": store}, running=False)
            service = BotService(queue.Queue())
            message = SimpleNamespace(
                message_id=10, message_thread_id=None, text="hello", caption=None,
                from_user=SimpleNamespace(id=55, is_bot=False, first_name="User", last_name=None, username=None),
                reply_to_message=None, sender_chat=None, reply_text=AsyncMock(),
            )
            update = SimpleNamespace(effective_message=message, effective_chat=SimpleNamespace(id=-1001))
            context = SimpleNamespace(application=app, bot=bot)

            async def start_polling(**kwargs):
                self.assertIs(app.bot_data.get("delivery_worker"), service.delivery_worker)
                app.updater.running = True

            async def start():
                app.running = True
                await on_message(update, context)
                # Re-delivery of the same update must not cause a second generation/send.
                await on_message(update, context)

            app.updater = SimpleNamespace(
                start_polling=AsyncMock(side_effect=start_polling), running=False, stop=AsyncMock()
            )
            app.initialize = AsyncMock()
            app.start = AsyncMock(side_effect=start)
            app.stop = AsyncMock()
            app.shutdown = AsyncMock()
            draft = "first answer ||| second answer" if extra_reply else "one answer"
            expected = ["first answer", "second answer"] if extra_reply else ["one answer"]
            with (
                patch("desktop_app.load_settings", return_value=SimpleNamespace(
                    database_path=store.path, legacy_targets_path=root / "missing.json",
                    initial_target_chat_id=-1001,
                )),
                patch("desktop_app.SQLiteStore", return_value=store),
                patch("desktop_app.TrainingExecutor"),
                patch("desktop_app.build_telegram_application", return_value=app),
                patch.object(LocalOllamaProvider, "create_reply", new=AsyncMock(return_value=draft)) as generate,
            ):
                task = asyncio.create_task(service._serve())
                try:
                    async def await_delivery():
                        while store.outbox_summary()["sent"] < len(expected):
                            if task.done():
                                await task
                                self.fail("desktop service exited before delivery")
                            await asyncio.sleep(0.01)
                    await asyncio.wait_for(await_delivery(), timeout=4)
                    self.assertEqual(sent_texts, expected)
                    self.assertEqual(bot.send_message.await_count, len(expected))
                    message.reply_text.assert_not_awaited()
                    generate.assert_awaited_once()
                    self.assertEqual(store.outbox_summary()["pending"], 0)
                    self.assertFalse(await service.delivery_worker.deliver_one())
                finally:
                    if service.stop_event is not None:
                        service.stop_event.set()
                    await asyncio.wait_for(task, timeout=2)
                self.assertNotIn("delivery_worker", app.bot_data)

    async def test_real_desktop_lifecycle_sends_once_through_outbox_only(self):
        await self.check_desktop_delivery(extra_reply=False)

    async def test_real_desktop_tenth_turn_sends_two_distinct_messages_only(self):
        await self.check_desktop_delivery(extra_reply=True)


if __name__ == "__main__":
    unittest.main()
