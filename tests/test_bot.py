import asyncio
import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

from app_paths import APP_ROOT, RESOURCE_ROOT, resolve_app_path
from bot import (
    Settings,
    authorized,
    build_telegram_application,
    command_add,
    command_chatid,
    command_help,
    command_list,
    command_list_llm,
    command_myid,
    command_remove,
    command_add_llm,
    command_remove_llm,
    enforce_unk_style,
    split_unk_replies,
    on_message,
    observe_update,
    is_admin,
    is_regular_non_command,
    parse_id_list,
    should_reply,
    should_llm_respond,
)
from dashboard import create_dashboard_app
from extensions import (
    ClownReplyProvider,
    LocalOllamaProvider,
    ReplyContext,
    finalize_llm_replies,
    is_degenerate_llm_response,
    is_unsafe_llm_response,
    reduce_reply_abbreviations,
)
from status_codes import CODEBOOK
from storage import (
    DEFAULT_LLM_SYSTEM_PROMPT,
    LEGACY_DEFAULT_LLM_SYSTEM_PROMPT,
    PREVIOUS_DEFAULT_LLM_SYSTEM_PROMPT,
    SQLiteStore,
    TargetLimitError,
)


class AppPathTests(unittest.TestCase):
    def test_relative_configured_paths_are_anchored_to_application_root(self):
        self.assertEqual(
            resolve_app_path("data/custom.sqlite3", APP_ROOT / "data" / "default.sqlite3"),
            (APP_ROOT / "data" / "custom.sqlite3").resolve(),
        )

    def test_absolute_and_default_paths_are_preserved(self):
        with tempfile.TemporaryDirectory() as temp:
            absolute = Path(temp) / "state.sqlite3"
            self.assertEqual(resolve_app_path(str(absolute), APP_ROOT / "unused"), absolute.resolve())
        self.assertEqual(
            resolve_app_path(None, APP_ROOT / "data" / "default.sqlite3"),
            (APP_ROOT / "data" / "default.sqlite3").resolve(),
        )
        self.assertTrue(RESOURCE_ROOT.is_absolute())


class StoreTests(unittest.TestCase):
    def make_store(self, root: Path, chat_id: int | None = -1001) -> SQLiteStore:
        return SQLiteStore(root / "bot.sqlite3", root / "targets.json", chat_id)

    def test_json_migration_add_remove_and_restart_persistence(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "targets.json").write_text('{"42":"Alice"}', encoding="utf-8")
            store = self.make_store(root)
            self.assertEqual(store.targets(), {42: "Alice"})
            self.assertTrue(store.add_target(43, "Bob"))
            self.assertFalse(store.add_target(43, "Robert"))
            store.record_successful_reply(1000)
            restarted = self.make_store(root)
            self.assertEqual(restarted.targets(), {42: "Alice", 43: "Bob"})
            self.assertEqual(restarted.runtime_settings()["last_reply_at"], 1000)
            self.assertEqual(restarted.cooldown_remaining(now=1029), 1)
            self.assertEqual(restarted.cooldown_remaining(now=1030), 0)
            self.assertTrue(restarted.remove_target(43))
            self.assertFalse(restarted.remove_target(43))

    def test_target_limit_and_settings_validation(self):
        with tempfile.TemporaryDirectory() as temp:
            store = self.make_store(Path(temp))
            for user_id in range(1, 6):
                store.add_target(user_id, str(user_id))
            with self.assertRaises(TargetLimitError):
                store.add_target(6, "6")
            with self.assertRaises(ValueError):
                store.update_runtime_settings(-1001, True, 0)

    def test_llm_target_list_is_independent_deduplicated_limited_and_persistent(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            store = self.make_store(root)
            self.assertTrue(store.add_llm_target(7, "Alice"))
            self.assertFalse(store.add_llm_target(7, "Alice changed"))
            self.assertEqual(store.llm_targets(), {7: "Alice"})
            # The clown and LLM allowlists are deliberately independent.
            self.assertTrue(store.add_target(7, "Alice"))
            for user_id in range(8, 57):
                self.assertTrue(store.add_llm_target(user_id, str(user_id)))
            with self.assertRaises(TargetLimitError):
                store.add_llm_target(57, "57")
            restarted = self.make_store(root)
            self.assertEqual(len(restarted.llm_targets()), 50)
            self.assertEqual(restarted.llm_targets()[7], "Alice")
            self.assertTrue(restarted.remove_llm_target(7))
            self.assertFalse(restarted.remove_llm_target(7))
            self.assertNotIn(7, restarted.llm_targets())
            self.assertIn(7, restarted.targets())

    def test_chat_observation_status_and_runtime_selection(self):
        with tempfile.TemporaryDirectory() as temp:
            store = self.make_store(Path(temp), None)
            store.observe_chat(-2001, "Test Group", "supergroup", "member", True)
            store.observe_chat(-2002, "Left Group", "group", "left", False)
            store.observe_chat(-3, "Private", "private", "member")
            self.assertEqual(len(store.chats()), 2)
            self.assertTrue(store.is_known_active_chat(-2001))
            self.assertFalse(store.is_known_active_chat(-2002))
            store.update_runtime_settings(-2001, False, 45)
            self.assertEqual(
                store.runtime_settings(),
                {
                    "active_chat_id": -2001,
                    "auto_reply_enabled": False,
                    "cooldown_seconds": 45,
                    "last_reply_at": None,
                },
            )

    def test_invalid_legacy_file_fails_without_claiming_migration(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "targets.json").write_text("bad", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "Legacy target file is invalid"):
                self.make_store(root)

    def test_llm_settings_and_training_sample_persistence(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            store = self.make_store(root)
            self.assertFalse(store.llm_settings()["enabled"])
            self.assertEqual(store.llm_settings()["model"], "llama3.2:3b")
            store.update_llm_settings(
                True,
                "http://127.0.0.1:11434/api/chat",
                "qwen2.5:0.5b",
                "测试提示词",
                10,
                200,
                style_filter_enabled=True,
            )
            sample_id = store.add_training_sample("你好", "你好呀")
            self.assertTrue(store.update_training_sample(sample_id, "今天好吗", "很好"))
            self.assertEqual(store.set_training_selection([sample_id]), 1)
            restarted = self.make_store(root)
            self.assertTrue(restarted.llm_settings()["enabled"])
            self.assertTrue(restarted.llm_settings()["style_filter_enabled"])
            self.assertEqual(restarted.training_samples()[0]["user_text"], "今天好吗")
            self.assertEqual(restarted.training_samples()[0]["selected_for_training"], 1)
            self.assertEqual(len(restarted.training_samples(selected_only=True)), 1)
            self.assertTrue(restarted.remove_training_sample(sample_id))
            with self.assertRaises(ValueError):
                store.update_llm_settings(True, "https://external.example/api", "x", "x", 1, 100)

    def test_llm_generation_status_is_persistent_and_contains_no_message_text(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            store = self.make_store(root)
            self.assertEqual(store.llm_generation_status()["status"], "idle")
            store.record_llm_generation_status(
                "generating", chat_id=-1001, user_id=42, timestamp=1234.5
            )
            restarted = self.make_store(root)
            status = restarted.llm_generation_status()
            self.assertEqual(status["status"], "generating")
            self.assertEqual(status["chat_id"], -1001)
            self.assertEqual(status["user_id"], 42)
            self.assertEqual(status["updated_at"], 1234.5)
            self.assertNotIn("message", status)
            with self.assertRaises(ValueError):
                store.record_llm_generation_status("unknown")

    def test_default_prompt_is_english_and_legacy_prompt_migrates_without_overwriting_custom(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            store = self.make_store(root)
            self.assertEqual(store.llm_settings()["system_prompt"], DEFAULT_LLM_SYSTEM_PROMPT)

            with store._connect() as connection:
                connection.execute(
                    "UPDATE settings SET value = ? WHERE key = 'llm_system_prompt'",
                    (LEGACY_DEFAULT_LLM_SYSTEM_PROMPT,),
                )
            migrated = self.make_store(root)
            self.assertEqual(migrated.llm_settings()["system_prompt"], DEFAULT_LLM_SYSTEM_PROMPT)
            self.assertNotIn("中文", DEFAULT_LLM_SYSTEM_PROMPT)
            self.assertIn("Reply only in English", DEFAULT_LLM_SYSTEM_PROMPT)
            self.assertIn("|||", DEFAULT_LLM_SYSTEM_PROMPT)
            self.assertIn("Do not use periods or exclamation marks", DEFAULT_LLM_SYSTEM_PROMPT)

            with migrated._connect() as connection:
                connection.execute(
                    "UPDATE settings SET value = ? WHERE key = 'llm_system_prompt'",
                    (PREVIOUS_DEFAULT_LLM_SYSTEM_PROMPT,),
                )
            migrated_previous = self.make_store(root)
            self.assertEqual(
                migrated_previous.llm_settings()["system_prompt"], DEFAULT_LLM_SYSTEM_PROMPT
            )

            custom = "custom prompt written in the dashboard"
            migrated_previous.update_llm_settings(
                False,
                "http://127.0.0.1:11434/api/chat",
                "llama3.2:3b",
                custom,
                0,
                300,
            )
            preserved = self.make_store(root)
            self.assertEqual(preserved.llm_settings()["system_prompt"], custom)

    def test_prompt_text_file_and_dashboard_settings_stay_in_sync(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            store = self.make_store(root)
            prompt_path = root / "llm_system_prompt.txt"
            self.assertEqual(prompt_path.read_text(encoding="utf-8").strip(), DEFAULT_LLM_SYSTEM_PROMPT)

            edited_prompt = "Reply only in English and keep it short."
            prompt_path.write_text(edited_prompt + "\n", encoding="utf-8")
            reloaded = self.make_store(root)
            self.assertEqual(reloaded.llm_settings()["system_prompt"], edited_prompt)

            panel_prompt = "Panel prompt is also synced to the editable file."
            reloaded.update_llm_settings(
                False,
                "http://127.0.0.1:11434/api/chat",
                "llama3.2:3b",
                panel_prompt,
                0,
                300,
            )
            self.assertEqual(prompt_path.read_text(encoding="utf-8").strip(), panel_prompt)
            self.assertEqual(self.make_store(root).llm_settings()["system_prompt"], panel_prompt)


class MessageAndAuthorizationTests(unittest.TestCase):
    def user(self, user_id, is_bot=False):
        return SimpleNamespace(id=user_id, is_bot=is_bot, first_name="User", last_name=None, username=None)

    def message(self, sender, **kwargs):
        defaults = dict(text=None, caption=None, effective_attachment=None, sender_chat=None)
        defaults.update(kwargs)
        return SimpleNamespace(from_user=sender, **defaults)

    def test_allowlist_and_id_parsing(self):
        self.assertEqual(parse_id_list("11, 22,,"), frozenset({11, 22}))
        with self.assertRaises(ValueError):
            parse_id_list("nope")
        self.assertTrue(is_admin(11, frozenset({11})))
        self.assertFalse(is_admin(None, frozenset({11})))
        self.assertFalse(is_admin(12, frozenset({11})))

    def test_message_filter_target_command_bot_senderless_media(self):
        self.assertTrue(should_reply(self.message(self.user(7), text="hello"), {7}, 99))
        self.assertTrue(should_reply(self.message(self.user(7), effective_attachment=object()), {7}, 99))
        self.assertFalse(should_reply(self.message(self.user(8), text="hello"), {7}, 99))
        self.assertFalse(should_reply(self.message(self.user(7), text="/addclown"), {7}, 99))
        self.assertFalse(should_reply(self.message(self.user(7), caption="/command"), {7}, 99))
        self.assertFalse(should_reply(self.message(self.user(7, True), text="hello"), {7}, 99))
        self.assertFalse(should_reply(self.message(self.user(99), text="🤡"), {99}, 99))
        self.assertFalse(should_reply(self.message(None, text="hello"), {7}, 99))
        self.assertFalse(
            should_reply(
                self.message(self.user(7), text="hello", sender_chat=SimpleNamespace(id=-100)),
                {7},
                99,
            )
        )
        self.assertFalse(is_regular_non_command(self.message(self.user(7))))

    def test_llm_trigger_does_not_require_target_membership(self):
        mentioned = self.message(self.user(55), text="hey @UnknowCornbot are you there")
        mentioned.reply_to_message = None
        self.assertTrue(should_llm_respond(mentioned, 99, "UnknowCornbot", "mention_or_reply"))
        ordinary = self.message(self.user(55), text="hello everyone")
        ordinary.reply_to_message = None
        self.assertFalse(should_llm_respond(ordinary, 99, "UnknowCornbot", "mention_or_reply"))
        self.assertTrue(should_llm_respond(ordinary, 99, "UnknowCornbot", "all_messages"))
        replied = self.message(self.user(55), text="what do you mean")
        replied.reply_to_message = SimpleNamespace(from_user=self.user(99, True))
        self.assertTrue(should_llm_respond(replied, 99, "UnknowCornbot", "mention_or_reply"))

    def test_llm_target_trigger_modes_and_filters(self):
        target = self.message(self.user(7), text="hello")
        ordinary = self.message(self.user(8), text="hello")
        target_media = self.message(self.user(7), effective_attachment=object())
        command = self.message(self.user(7), text="/listllm")
        bot_message = self.message(self.user(99, True), text="hello")
        senderless = self.message(None, text="hello")
        anonymous = self.message(self.user(7), text="hello", sender_chat=SimpleNamespace(id=-100))

        self.assertTrue(should_llm_respond(target, 99, "UnknowCornbot", "targets_only", {7}))
        self.assertFalse(should_llm_respond(ordinary, 99, "UnknowCornbot", "targets_only", {7}))
        self.assertTrue(should_llm_respond(target_media, 99, "UnknowCornbot", "targets_only", {7}))
        self.assertFalse(should_llm_respond(command, 99, "UnknowCornbot", "targets_only", {7}))
        self.assertFalse(should_llm_respond(bot_message, 99, "UnknowCornbot", "targets_only", {7}))
        self.assertFalse(should_llm_respond(senderless, 99, "UnknowCornbot", "targets_only", {7}))
        self.assertFalse(should_llm_respond(anonymous, 99, "UnknowCornbot", "targets_only", {7}))
        self.assertTrue(should_llm_respond(target, 99, "UnknowCornbot", "mention_reply_or_targets", {7}))
        self.assertFalse(should_llm_respond(ordinary, 99, "UnknowCornbot", "mention_reply_or_targets", {7}))
        mentioned = self.message(self.user(8), text="hey @UnknowCornbot")
        self.assertTrue(should_llm_respond(mentioned, 99, "UnknowCornbot", "mention_reply_or_targets", {7}))
        media_all = self.message(self.user(8), effective_attachment=object())
        self.assertTrue(should_llm_respond(media_all, 99, "UnknowCornbot", "all_messages", set()))

    def test_unk_style_is_english_lowercase_and_avoids_nt_contractions(self):
        self.assertEqual(enforce_unk_style("I don't know, 你好 😅"), "i dont know,")
        self.assertEqual(enforce_unk_style("I CAN'T BELIEVE THIS!"), "I CANT BELIEVE THIS")
        self.assertEqual(enforce_unk_style("你好"), "?")
        self.assertEqual(enforce_unk_style("that is bullshit"), "that is bullshit")
        self.assertEqual(enforce_unk_style("bro. 🤣!"), "bro 🤣")
        self.assertEqual(split_unk_replies("? ||| wdym bro! 🤡"), ["?", "wdym bro 🤡"])
        self.assertEqual(
            split_unk_replies("wdym bro? that fat clown logic is fucking low"),
            ["wdym bro?", "that fat clown logic is fucking low"],
        )
        self.assertEqual(len(split_unk_replies("one two three four five six seven eight nine ten eleven twelve")), 2)


class MockMessage:
    def __init__(self, reply_to_message=None, from_user=None, text=None):
        self.reply_to_message = reply_to_message
        self.from_user = from_user
        self.text = text
        self.caption = None
        self.effective_attachment = None
        self.replies = []
        self.reactions = []

    async def reply_text(self, value):
        self.replies.append(str(value))

    async def set_reaction(self, value):
        self.reactions.append(value)


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = SQLiteStore(Path(self.temp.name) / "db.sqlite3", Path(self.temp.name) / "missing.json", -1001)
        self.settings = Settings(
            token="unused-test-token",
            admin_user_ids=frozenset({11}),
            initial_target_chat_id=-1001,
            database_path=Path(self.temp.name) / "db.sqlite3",
            legacy_targets_path=Path(self.temp.name) / "missing.json",
            dashboard_password="",
            dashboard_session_secret="",
            dashboard_cookie_secure=False,
            host="127.0.0.1",
            port=8000,
        )
        self.context = SimpleNamespace(
            application=SimpleNamespace(bot_data={"settings": self.settings, "store": self.store}),
            bot=SimpleNamespace(id=99),
        )

    def tearDown(self):
        self.temp.cleanup()

    def update(self, user_id=11, chat_id=-1001, reply_user=None):
        replied = SimpleNamespace(from_user=reply_user) if reply_user is not None else None
        message = MockMessage(replied)
        return SimpleNamespace(
            effective_user=SimpleNamespace(id=user_id),
            effective_chat=SimpleNamespace(id=chat_id),
            effective_message=message,
        ), message

    def test_admin_no_reply_add_remove_and_list_codes(self):
        update, message = self.update()
        asyncio.run(command_add(update, self.context))
        self.assertEqual(message.replies, ["400"])

        update, message = self.update(reply_user=SimpleNamespace(id=22, is_bot=False, first_name="Alice", last_name=None, username=None))
        asyncio.run(command_add(update, self.context))
        self.assertEqual(message.replies, ["201"])
        update, message = self.update(reply_user=SimpleNamespace(id=22, is_bot=False, first_name="Alice", last_name=None, username=None))
        asyncio.run(command_add(update, self.context))
        self.assertEqual(message.replies, ["200"])

        update, message = self.update()
        asyncio.run(command_list(update, self.context))
        self.assertEqual(message.replies, ["105"])
        update, message = self.update(reply_user=SimpleNamespace(id=22, is_bot=False, first_name="Alice", last_name=None, username=None))
        asyncio.run(command_remove(update, self.context))
        self.assertEqual(message.replies, ["202"])
        update, message = self.update()
        asyncio.run(command_list(update, self.context))
        self.assertEqual(message.replies, ["106"])

    def test_unauthorized_wrong_chat_anonymous_and_bot_codes(self):
        update, message = self.update(user_id=12)
        asyncio.run(command_add(update, self.context))
        self.assertEqual(message.replies, ["401"])
        update, message = self.update(chat_id=-2000)
        asyncio.run(command_add(update, self.context))
        self.assertEqual(message.replies, ["403"])
        update, message = self.update()
        update.effective_message.reply_to_message = SimpleNamespace(from_user=None)
        asyncio.run(command_add(update, self.context))
        self.assertEqual(message.replies, ["404"])
        update, message = self.update(reply_user=SimpleNamespace(id=33, is_bot=True, first_name="Bot", last_name=None, username=None))
        asyncio.run(command_add(update, self.context))
        self.assertEqual(message.replies, ["422"])

    def test_llm_target_commands_are_numeric_and_reject_anonymous_sender(self):
        update, message = self.update()
        asyncio.run(command_add_llm(update, self.context))
        self.assertEqual(message.replies, ["400"])

        target = SimpleNamespace(
            id=44, is_bot=False, first_name="LLM", last_name="Target", username="target"
        )
        update, message = self.update(reply_user=target)
        asyncio.run(command_add_llm(update, self.context))
        self.assertEqual(message.replies, ["203"])
        update, message = self.update(reply_user=target)
        asyncio.run(command_add_llm(update, self.context))
        self.assertEqual(message.replies, ["204"])
        update, message = self.update()
        asyncio.run(command_list_llm(update, self.context))
        self.assertEqual(message.replies, ["108"])

        update, message = self.update(reply_user=target)
        asyncio.run(command_remove_llm(update, self.context))
        self.assertEqual(message.replies, ["205"])
        update, message = self.update()
        asyncio.run(command_list_llm(update, self.context))
        self.assertEqual(message.replies, ["109"])

        update, message = self.update()
        update.effective_message.reply_to_message = SimpleNamespace(
            from_user=target, sender_chat=SimpleNamespace(id=-1001)
        )
        asyncio.run(command_add_llm(update, self.context))
        self.assertEqual(message.replies, ["404"])

        update, message = self.update(user_id=12)
        asyncio.run(command_add_llm(update, self.context))
        self.assertEqual(message.replies, ["401"])

    def test_id_and_help_commands_are_numeric_only(self):
        update, message = self.update()
        asyncio.run(command_myid(update, self.context))
        self.assertEqual(message.replies, ["11"])
        asyncio.run(command_chatid(update, self.context))
        self.assertEqual(message.replies[-1], "-1001")
        asyncio.run(command_help(update, self.context))
        self.assertEqual(message.replies[-1], "107")
        self.assertTrue(all(reply.isdigit() or reply.startswith("-") and reply[1:].isdigit() for reply in message.replies))

    def test_telegram_application_builds_handlers_without_network(self):
        app = build_telegram_application(self.settings, self.store)
        self.assertGreaterEqual(sum(len(group) for group in app.handlers.values()), 8)

    def test_observes_a_group_on_first_received_update(self):
        observed = set()
        self.context.application.bot_data["observed_chat_ids"] = observed
        update = SimpleNamespace(
            my_chat_member=None,
            effective_chat=SimpleNamespace(id=-2001, title="Observed", type="supergroup"),
        )
        asyncio.run(observe_update(update, self.context))
        asyncio.run(observe_update(update, self.context))
        self.assertEqual(observed, {-2001})
        self.assertIn(-2001, {chat["chat_id"] for chat in self.store.chats()})

    def test_shared_cooldown_skips_during_window_and_replies_at_boundary(self):
        self.store.add_target(22, "Alice")
        self.store.update_runtime_settings(-1001, True, 30)
        sender = SimpleNamespace(id=22, is_bot=False, first_name="Alice", last_name=None, username=None)
        message = MockMessage(from_user=sender, text="hello")
        update = SimpleNamespace(effective_message=message, effective_chat=SimpleNamespace(id=-1001))

        class Provider:
            async def create_reply(self, context):
                return "🤡"

        class ClockStore:
            def __init__(self, base):
                self.base = base
                self.now = 1000.0
                self.last = None

            def __getattr__(self, key):
                return getattr(self.base, key)

            def cooldown_remaining(self, now=None):
                if self.last is None:
                    return 0.0
                return max(0.0, 30 - (self.now - self.last))

            def record_successful_reply(self, timestamp=None):
                self.last = self.now
                self.base.record_successful_reply(self.now)

        store = ClockStore(self.store)
        context = SimpleNamespace(
            application=SimpleNamespace(
                bot_data={"store": store, "reply_provider": Provider()}
            ),
            bot=SimpleNamespace(id=99),
        )
        asyncio.run(on_message(update, context))
        self.assertEqual(message.replies, ["🤡"])
        self.assertEqual(message.reactions, ["🤡"])
        store.now = 1029.0
        asyncio.run(on_message(update, context))
        self.assertEqual(message.replies, ["🤡"])
        self.assertEqual(message.reactions, ["🤡", "🤡"])
        store.now = 1030.0
        asyncio.run(on_message(update, context))
        self.assertEqual(message.replies, ["🤡", "🤡"])
        self.assertEqual(message.reactions, ["🤡", "🤡", "🤡"])

    def test_targeted_llm_reply_is_independent_from_clown_targets_and_uses_llm_cooldown(self):
        self.store.add_llm_target(55, "LLM user")
        self.store.update_llm_settings(
            True,
            "http://127.0.0.1:11434/api/chat",
            "llama3.2:3b",
            "reply briefly",
            30,
            200,
            trigger_mode="targets_only",
        )
        sender = SimpleNamespace(id=55, is_bot=False, first_name="LLM", last_name="user", username=None)
        message = MockMessage(from_user=sender, text="hello")
        update = SimpleNamespace(effective_message=message, effective_chat=SimpleNamespace(id=-1001))
        context = SimpleNamespace(
            application=SimpleNamespace(bot_data={"store": self.store, "llm_history": {}}),
            bot=SimpleNamespace(id=99, username="UnknowCornbot"),
        )
        with patch.object(LocalOllamaProvider, "create_reply", new=AsyncMock(return_value="short answer")) as reply:
            asyncio.run(on_message(update, context))
            self.assertEqual(message.replies, [])
            self.assertEqual(self.store.outbox_summary()["pending"], 1)
            self.assertEqual(message.reactions, [])
            self.assertEqual(reply.await_count, 1)
            self.assertEqual(self.store.llm_generation_status()["status"], "queued")
            # A second target message during the LLM cooldown is ignored, not queued.
            message2 = MockMessage(from_user=sender, text="another")
            update2 = SimpleNamespace(effective_message=message2, effective_chat=SimpleNamespace(id=-1001))
            asyncio.run(on_message(update2, context))
            self.assertEqual(message2.replies, [])
            self.assertEqual(reply.await_count, 1)
            cooldown = self.store.llm_generation_status()
            self.assertEqual(cooldown["status"], "cooldown")
            self.assertEqual(cooldown["chat_id"], -1001)
            self.assertEqual(cooldown["user_id"], 55)

    def test_same_telegram_message_is_not_generated_or_queued_twice(self):
        self.store.add_llm_target(57, "Replay user")
        self.store.update_llm_settings(
            True,
            "http://127.0.0.1:11434/api/chat",
            "llama3.2:3b",
            "reply briefly",
            0,
            200,
            trigger_mode="targets_only",
        )
        sender = SimpleNamespace(id=57, is_bot=False, first_name="Replay", last_name=None, username=None)
        message = MockMessage(from_user=sender, text="hello")
        message.message_id = 777
        message.message_thread_id = None
        update = SimpleNamespace(
            update_id=888,
            effective_message=message,
            effective_chat=SimpleNamespace(id=-1001),
        )
        context = SimpleNamespace(
            application=SimpleNamespace(bot_data={"store": self.store, "llm_history": {}}),
            bot=SimpleNamespace(id=99, username="UnknowCornbot"),
        )
        with patch.object(
            LocalOllamaProvider, "create_reply", new=AsyncMock(return_value="one answer")
        ) as reply:
            asyncio.run(on_message(update, context))
            asyncio.run(on_message(update, context))
            self.assertEqual(reply.await_count, 1)
            self.assertEqual(message.replies, [])
            self.assertEqual(self.store.outbox_summary()["pending"], 1)

    def test_only_tenth_llm_turn_may_send_two_distinct_replies(self):
        self.store.add_llm_target(58, "Tenth user")
        self.store.update_llm_settings(
            True,
            "http://127.0.0.1:11434/api/chat",
            "llama3.2:3b",
            "reply briefly",
            0,
            200,
            trigger_mode="targets_only",
        )
        for index in range(1, 10):
            key = f"llm:-1001:{index}"
            self.store.claim_llm_reply_source(key)
            self.store.complete_llm_reply_source(key)
        sender = SimpleNamespace(id=58, is_bot=False, first_name="Tenth", last_name=None, username=None)
        message = MockMessage(from_user=sender, text="hello")
        message.message_id = 10
        message.message_thread_id = None
        update = SimpleNamespace(
            update_id=10,
            effective_message=message,
            effective_chat=SimpleNamespace(id=-1001),
        )
        context = SimpleNamespace(
            application=SimpleNamespace(bot_data={"store": self.store, "llm_history": {}}),
            bot=SimpleNamespace(id=99, username="UnknowCornbot"),
        )
        with patch.object(
            LocalOllamaProvider,
            "create_reply",
            new=AsyncMock(return_value="first answer ||| second answer"),
        ) as reply:
            asyncio.run(on_message(update, context))
            self.assertEqual(message.replies, [])
            self.assertEqual(self.store.outbox_summary()["pending"], 2)
            self.assertTrue(reply.await_args.kwargs["extra_reply"])

    def test_llm_failure_status_reports_phase_without_exception_message(self):
        self.store.add_llm_target(56, "Failure user")
        self.store.update_llm_settings(
            True,
            "http://127.0.0.1:11434/api/chat",
            "llama3.2:3b",
            "reply briefly",
            0,
            200,
            trigger_mode="targets_only",
        )
        sender = SimpleNamespace(id=56, is_bot=False, first_name="Failure", last_name=None, username=None)
        message = MockMessage(from_user=sender, text="private message contents")
        update = SimpleNamespace(effective_message=message, effective_chat=SimpleNamespace(id=-1001))
        context = SimpleNamespace(
            application=SimpleNamespace(bot_data={"store": self.store, "llm_history": {}}),
            bot=SimpleNamespace(id=99, username="UnknowCornbot"),
        )
        with patch.object(
            LocalOllamaProvider,
            "create_reply",
            new=AsyncMock(side_effect=RuntimeError("secret exception contents")),
        ):
            asyncio.run(on_message(update, context))
        status = self.store.llm_generation_status()
        self.assertEqual(status["status"], "failed")
        self.assertEqual(status["error_type"], "RuntimeError")
        self.assertEqual(status["detail"], "ollama_generation")
        self.assertNotIn("secret", json.dumps(status))
        self.assertNotIn("private message", json.dumps(status))


class ExtensionTests(unittest.TestCase):
    def test_wdym_family_is_limited_across_ten_replies(self):
        provider = LocalOllamaProvider(
            "http://127.0.0.1:11434/api/chat", "model", "prompt", 300,
            recent_replies=["wdym bro"] + [f"other answer {index}" for index in range(8)],
        )
        self.assertTrue(provider._overuses_wdym("what do you mean by that?"))
        self.assertTrue(provider._overuses_wdym("WDYM this time"))
        self.assertFalse(provider._overuses_wdym("that is a different subject"))
        provider.recent_replies.append("one more different answer")
        self.assertFalse(provider._overuses_wdym("wdym by that"))
        self.assertTrue(provider._overuses_wdym("wdym now ||| what do you mean later"))

    def test_wdym_repeat_is_regenerated_not_just_spelled_out(self):
        provider = LocalOllamaProvider(
            "http://127.0.0.1:11434/api/chat", "model", "prompt", 300,
            recent_replies=["what do you mean bro"],
        )
        context = ReplyContext(-1, 2, "Alice", "hello", "text")
        with patch.object(provider, "_request", side_effect=[
            "wdym now", "hello there"
        ]) as request:
            self.assertEqual(asyncio.run(provider.create_reply(context)), "hello there")
            self.assertEqual(request.call_count, 2)
        with patch.object(provider, "_request", side_effect=["wdym again", "what do you mean now"]):
            fallback = asyncio.run(provider.create_reply(context))
            self.assertFalse(provider._contains_wdym(fallback))

    def test_abbreviation_count_is_halved_without_touching_normal_words(self):
        self.assertEqual(
            reduce_reply_abbreviations(["idk rn", "wdym fr"]),
            ["idk rn", "what do you mean for real"],
        )
        self.assertEqual(reduce_reply_abbreviations(["idk"]), ["i do not know"])
        self.assertEqual(reduce_reply_abbreviations(["idea for real"]), ["idea for real"])

    def test_normal_round_is_one_complete_message_and_deduplicates_variants(self):
        long_reply = "one two three four five six seven eight nine ten eleven twelve"
        self.assertEqual(
            finalize_llm_replies(long_reply, True, allow_multiple=False), [long_reply]
        )
        self.assertEqual(
            finalize_llm_replies("first answer ||| second answer", False, allow_multiple=False),
            ["first answer"],
        )
        self.assertEqual(
            finalize_llm_replies("WDYM bro! ||| what do you mean bro", False),
            ["what do you mean bro"],
        )

    def test_provider_retries_duplicate_parts_and_remembers_individual_parts(self):
        provider = LocalOllamaProvider(
            "http://127.0.0.1:11434/api/chat", "model", "prompt", 300,
            history=[{"role": "assistant", "content": "previous answer ||| second answer"}],
        )
        self.assertTrue(provider._matches_recent_reply("SECOND answer!"))
        context = ReplyContext(-1, 2, "Alice", "hello", "text")
        with patch.object(provider, "_request", side_effect=[
            "WDYM bro! ||| what do you mean bro", "first idea ||| different idea"
        ]) as request:
            self.assertEqual(
                asyncio.run(provider.create_reply(context, extra_reply=True)),
                "first idea ||| different idea",
            )
            self.assertEqual(request.call_count, 2)
            self.assertTrue(request.call_args.args[-1])

    def test_default_async_provider(self):
        context = ReplyContext(-1, 2, "Alice", "hello", "text")
        self.assertEqual(asyncio.run(ClownReplyProvider().create_reply(context)), "🤡")

    def test_ollama_messages_use_exact_prompt_and_prompt_first_mode_preserves_output(self):
        prompt = "Exact system prompt with punctuation! 请保留。"
        provider = LocalOllamaProvider(
            "http://127.0.0.1:11434/api/chat",
            "model",
            prompt,
            300,
            examples=[{"user_text": "example input", "assistant_text": "example output"}],
        )
        context = ReplyContext(-1, 2, "Alice", "hello", "text")
        messages = provider.build_messages(context)
        self.assertEqual(messages[0], {"role": "system", "content": prompt})
        self.assertEqual(
            messages[1:3],
            [
                {"role": "user", "content": "Sender: example\nMessage: example input"},
                {"role": "assistant", "content": "example output"},
            ],
        )
        self.assertEqual(messages[-1]["content"], "Sender: Alice\nMessage: hello")
        self.assertEqual(
            provider.prompt_receipt(),
            {"sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(), "length": len(prompt)},
        )
        self.assertEqual(
            finalize_llm_replies("First reply! ||| 第二条。", False),
            ["?"],
        )

    def test_corrupted_or_non_english_model_output_is_blocked_and_retried(self):
        self.assertTrue(is_degenerate_llm_response("idk bro@@@@@@@@@@@@@@@@"))
        self.assertTrue(is_degenerate_llm_response("عمار@@@@@@@@"))
        self.assertTrue(is_degenerate_llm_response("давать"))
        self.assertTrue(is_degenerate_llm_response("w"))
        self.assertTrue(is_degenerate_llm_response("ars"))
        self.assertFalse(is_degenerate_llm_response("idk bro that was weird"))
        self.assertEqual(finalize_llm_replies("давать@@@@@@", False), ["?"])
        self.assertEqual(
            finalize_llm_replies("WTF! idk bro this is", False),
            ["wtf i do not know bro"],
        )
        self.assertTrue(is_degenerate_llm_response("bro that is wild bro that is wild bro that is wild"))
        self.assertFalse(is_degenerate_llm_response("bro that is wild bro that is wild"))

        provider = LocalOllamaProvider(
            "http://127.0.0.1:11434/api/chat",
            "model",
            "prompt",
            300,
            history=[{"role": "assistant", "content": "wdym bro"}],
        )
        context = ReplyContext(-1, 2, "Alice", "hello", "text")
        with patch.object(
            provider,
            "_request",
            side_effect=["wdym bro", "new short answer"],
        ) as request:
            self.assertEqual(asyncio.run(provider.create_reply(context)), "new short answer")
            self.assertEqual(request.call_count, 2)

        with patch.object(provider, "_request", side_effect=["@@@@@@", "давать"]):
            fallback = asyncio.run(provider.create_reply(context))
            self.assertFalse(is_degenerate_llm_response(fallback))
            self.assertIn(
                fallback,
                {
                    "i do not understand",
                    "not sure what you mean",
                    "try saying that another way",
                    "that is not clear yet",
                },
            )

    def test_unsafe_llm_output_is_blocked_but_ordinary_profanity_is_allowed(self):
        for unsafe in (
            "go kill yourself",
            "kys",
            "i will kill you",
            "I'll kill you",
            "n-i-g-g-e-r",
            "low race",
            "retarded",
        ):
            with self.subTest(unsafe=unsafe):
                self.assertTrue(is_unsafe_llm_response(unsafe))
                self.assertEqual(finalize_llm_replies(unsafe, False), ["?"])
                self.assertEqual(finalize_llm_replies(unsafe, True), ["?"])

        self.assertEqual(finalize_llm_replies("ki.ll yourself", False), ["?"])
        self.assertEqual(finalize_llm_replies("wdym bro ||| wdym bro", False), ["what do you mean bro"])

        ordinary = "bro that is fucking clown ass"
        self.assertFalse(is_unsafe_llm_response(ordinary))
        self.assertEqual(finalize_llm_replies(ordinary, False), [ordinary])

        provider = LocalOllamaProvider(
            "http://127.0.0.1:11434/api/chat", "model", "prompt", 300
        )
        context = ReplyContext(-1, 2, "Alice", "hello", "text")
        with patch.object(
            provider,
            "_request",
            side_effect=["go kill yourself", "a safer fucking reply"],
        ) as request:
            self.assertEqual(asyncio.run(provider.create_reply(context)), "a safer fucking reply")
            self.assertEqual(request.call_count, 2)
        with patch.object(provider, "_request", side_effect=["kys", "low race"]):
            fallback = asyncio.run(provider.create_reply(context))
            self.assertFalse(is_unsafe_llm_response(fallback))
            self.assertNotIn("fucking", fallback.lower())

    def test_ollama_health_requires_selected_model_to_be_installed(self):
        provider = LocalOllamaProvider(
            "http://127.0.0.1:11434/api/chat", "llama3.2:3b", "prompt", 300
        )
        with patch(
            "extensions.urllib.request.urlopen",
            return_value=io.BytesIO(b'{"models":[{"name":"qwen2.5:0.5b"}]}'),
        ):
            self.assertFalse(asyncio.run(provider.health()))
        with patch(
            "extensions.urllib.request.urlopen",
            return_value=io.BytesIO(b'{"models":[{"name":"llama3.2:3b"}]}'),
        ):
            self.assertTrue(asyncio.run(provider.health()))


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = SQLiteStore(Path(self.temp.name) / "db.sqlite3", Path(self.temp.name) / "missing.json", None)
        self.store.observe_chat(-1007, "Panel Group", "supergroup", "member", True)
        self.store.add_target(7, "Alice")
        self.training_executor = MagicMock()
        self.training_executor.preflight.return_value = {
            "available": False,
            "reason": "training_dependencies_missing",
            "python_configured": True,
            "dependencies": {"torch": False},
            "cuda_available": False,
            "allow_cpu": False,
            "quantization": "none",
        }
        self.training_executor.status.side_effect = lambda job_id: {
            "job_id": job_id,
            "status": "prepared",
        }
        self.training_executor.log_tail.return_value = ""
        app = create_dashboard_app(
            self.store,
            "correct-password",
            "test-session-secret-long-enough",
            False,
            training_executor=self.training_executor,
        )
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        self.temp.cleanup()

    def login(self):
        return self.client.post("/api/login", json={"password": "correct-password"})

    def test_auth_login_wrong_password_state_and_csrf(self):
        page = self.client.get("/")
        self.assertEqual(page.status_code, 200)
        self.assertIn("UnknowCornbot", page.text)
        self.assertEqual(self.client.get("/api/state").status_code, 401)
        self.assertEqual(self.client.post("/api/login", json={"password": "wrong"}).status_code, 401)
        result = self.login()
        self.assertEqual(result.status_code, 200)
        csrf = result.json()["csrf_token"]
        self.assertEqual(self.client.post("/api/logout").status_code, 403)
        state = self.client.get("/api/state")
        self.assertEqual(state.status_code, 200)
        self.assertEqual(state.json()["targets"][0]["user_id"], 7)
        self.assertEqual(state.json()["llm_targets"], [])
        self.assertEqual(state.json()["llm_runtime"]["status"], "idle")
        self.assertEqual(state.json()["settings"]["cooldown_seconds"], 30)
        self.assertIn("database", state.json())
        self.assertIn(
            "training_samples",
            {table["name"] for table in state.json()["database"]["tables"]},
        )
        self.assertEqual(state.json()["codes"], {str(key): value for key, value in CODEBOOK.items()})
        self.assertEqual(
            [item["command"] for item in state.json()["commands"]],
            [
                "/addclown",
                "/removeclown",
                "/listclowns",
                "/clownhelp",
                "/myid",
                "/chatid",
                "/addllm",
                "/removellm",
                "/listllm",
            ],
        )
        runtime = self.client.get("/api/llm/runtime")
        self.assertEqual(runtime.status_code, 200)
        self.assertEqual(runtime.json()["status"], "idle")
        self.assertEqual(self.client.post("/api/logout", headers={"X-CSRF-Token": csrf}).status_code, 200)

    def test_settings_and_target_removal(self):
        login = self.login()
        csrf = login.json()["csrf_token"]
        headers = {"X-CSRF-Token": csrf}
        response = self.client.post(
            "/api/settings",
            headers=headers,
            json={"active_chat_id": -1007, "auto_reply_enabled": False, "cooldown_seconds": 60},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.store.runtime_settings()["cooldown_seconds"], 60)
        invalid = self.client.post(
            "/api/settings",
            headers=headers,
            json={"active_chat_id": -2000, "auto_reply_enabled": True, "cooldown_seconds": 30},
        )
        self.assertEqual(invalid.status_code, 422)
        removed = self.client.post("/api/targets/7/remove", headers=headers)
        self.assertEqual(removed.status_code, 200)
        self.assertEqual(self.store.targets(), {})

    def test_llm_target_dashboard_state_settings_and_csrf_protected_removal(self):
        self.store.add_llm_target(44, "LLM Target")
        login = self.login()
        headers = {"X-CSRF-Token": login.json()["csrf_token"]}
        state = self.client.get("/api/state")
        self.assertEqual(state.status_code, 200)
        self.assertEqual(state.json()["llm_targets"], [{"user_id": 44, "display_name": "LLM Target"}])
        saved = self.client.post(
            "/api/llm/settings",
            headers=headers,
            json={
                "enabled": True,
                "endpoint": "http://127.0.0.1:11434/api/chat",
                "model": "llama3.2:3b",
                "trigger_mode": "targets_only",
                "system_prompt": "reply briefly",
                "cooldown_seconds": 0,
                "max_chars": 200,
                "style_filter_enabled": False,
            },
        )
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(self.store.llm_settings()["trigger_mode"], "targets_only")
        self.assertEqual(self.client.post("/api/llm-targets/44/remove").status_code, 403)
        removed = self.client.post("/api/llm-targets/44/remove", headers=headers)
        self.assertEqual(removed.status_code, 200)
        self.assertEqual(self.store.llm_targets(), {})
        self.assertEqual(self.client.post("/api/llm-targets/44/remove", headers=headers).status_code, 404)

    def test_llm_settings_and_training_sample_api(self):
        login = self.login()
        headers = {"X-CSRF-Token": login.json()["csrf_token"]}
        llm = self.client.post(
            "/api/llm/settings",
            headers=headers,
            json={
                "enabled": False,
                "endpoint": "http://127.0.0.1:11434/api/chat",
                "model": "qwen2.5:0.5b",
                "trigger_mode": "mention_or_reply",
                "system_prompt": "简短回复",
                "cooldown_seconds": 15,
                "max_chars": 200,
                "style_filter_enabled": False,
            },
        )
        self.assertEqual(llm.status_code, 200)
        added = self.client.post(
            "/api/training-samples",
            headers=headers,
            json={"user_text": "你好", "assistant_text": "你好呀"},
        )
        self.assertEqual(added.status_code, 200)
        sample_id = added.json()["id"]
        updated = self.client.put(
            f"/api/training-samples/{sample_id}",
            headers=headers,
            json={"user_text": "今天好吗", "assistant_text": "很好"},
        )
        self.assertEqual(updated.status_code, 200)
        second = self.client.post(
            "/api/training-samples",
            headers=headers,
            json={"user_text": "第二个问题", "assistant_text": "第二个回答"},
        )
        second_id = second.json()["id"]
        no_csrf = self.client.post(
            "/api/training-samples/selection",
            json={"sample_ids": [sample_id]},
        )
        self.assertEqual(no_csrf.status_code, 403)
        selection = self.client.post(
            "/api/training-samples/selection",
            headers=headers,
            json={"sample_ids": [sample_id]},
        )
        self.assertEqual(selection.status_code, 200)
        self.assertEqual(selection.json()["selected_count"], 1)
        state = self.client.get("/api/state").json()
        selected = {row["id"]: row["selected_for_training"] for row in state["training_samples"]}
        self.assertEqual(selected, {second_id: 0, sample_id: 1})
        self.assertEqual(state["training_runtime"]["selected_sample_count"], 1)
        selected_export = self.client.get("/api/training-samples/export?selected=true")
        self.assertEqual(selected_export.status_code, 200)
        self.assertIn("filename=\"selected-training-samples.jsonl\"", selected_export.headers["content-disposition"])
        selected_record = json.loads(selected_export.text)
        self.assertEqual(selected_record["messages"][0]["content"], "简短回复")
        self.assertEqual(selected_record["messages"][1]["content"], "今天好吗")
        self.assertEqual(selected_record["messages"][2]["content"], "很好")
        job = self.client.post(
            "/api/training-jobs",
            headers=headers,
            json={
                "name": "test snapshot",
                "base_model": "Qwen/Qwen2.5-0.5B-Instruct",
                "output_model": "unk-test-lora",
                "config": {
                    "epochs": 3,
                    "learning_rate": 0.0002,
                    "batch_size": 1,
                    "max_length": 512,
                    "lora_r": 8,
                    "lora_alpha": 16,
                },
            },
        )
        self.assertEqual(job.status_code, 200)
        job_id = job.json()["id"]
        state = self.client.get("/api/state").json()
        self.assertEqual(state["training_jobs"][0]["sample_count"], 1)
        self.assertEqual(
            state["training_jobs"][0]["prompt_sha256"],
            hashlib.sha256("简短回复".encode("utf-8")).hexdigest(),
        )
        bundle = self.client.get(f"/api/training-jobs/{job_id}/bundle")
        self.assertEqual(bundle.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(bundle.content)) as archive:
            self.assertEqual(
                set(archive.namelist()),
                {"dataset.jsonl", "manifest.json", "prompt.txt", "README.txt"},
            )
            self.assertEqual(archive.read("prompt.txt").decode("utf-8"), "简短回复")
            bundle_record = json.loads(archive.read("dataset.jsonl").decode("utf-8"))
            self.assertEqual(bundle_record["messages"][1]["content"], "今天好吗")
        deleted_job = self.client.delete(f"/api/training-jobs/{job_id}", headers=headers)
        self.assertEqual(deleted_job.status_code, 200)
        exported = self.client.get("/api/training-samples/export")
        self.assertEqual(exported.status_code, 200)
        self.assertIn('"role": "assistant"', exported.text)
        self.assertEqual(len(exported.text.strip().splitlines()), 2)
        self.store.set_training_selection([])
        empty_selected_export = self.client.get("/api/training-samples/export?selected=true")
        self.assertEqual(empty_selected_export.status_code, 422)
        imported = self.client.post(
            "/api/training-samples/import",
            headers=headers,
            json={"jsonl": '{"user_text":"A","assistant_text":"B"}'},
        )
        self.assertEqual(imported.json()["imported"], 1)
        deleted = self.client.delete(f"/api/training-samples/{sample_id}", headers=headers)
        self.assertEqual(deleted.status_code, 200)

    def test_real_training_executor_routes_are_authenticated_and_report_honest_state(self):
        self.assertEqual(self.client.get("/api/training/runtime").status_code, 401)
        login = self.login()
        headers = {"X-CSRF-Token": login.json()["csrf_token"]}
        sample = self.client.post(
            "/api/training-samples",
            headers=headers,
            json={"user_text": "hello", "assistant_text": "hi"},
        ).json()["id"]
        self.client.post(
            "/api/training-samples/selection",
            headers=headers,
            json={"sample_ids": [sample]},
        )
        job_id = self.client.post(
            "/api/training-jobs",
            headers=headers,
            json={
                "name": "real training",
                "base_model": "local/model",
                "output_model": "adapter-v1",
                "config": {"epochs": 1, "max_length": 128},
            },
        ).json()["id"]

        runtime = self.client.get("/api/training/runtime")
        self.assertEqual(runtime.status_code, 200)
        self.assertEqual(runtime.json()["reason"], "training_dependencies_missing")
        self.training_executor.preflight.assert_called_with(force=True)
        self.assertEqual(
            self.client.post(f"/api/training-jobs/{job_id}/start").status_code,
            403,
        )

        current = {"status": "queued"}
        self.training_executor.start.return_value = {
            "job_id": job_id,
            "status": "queued",
            "pid": 123,
        }
        self.training_executor.status.side_effect = lambda requested_id: {
            "job_id": requested_id,
            "status": current["status"],
            "phase": "training" if current["status"] == "running" else current["status"],
        }
        self.training_executor.log_tail.return_value = "training output"
        started = self.client.post(
            f"/api/training-jobs/{job_id}/start", headers=headers
        )
        self.assertEqual(started.status_code, 200)
        self.assertEqual(started.json()["status"], "queued")
        self.assertEqual(self.training_executor.start.call_args.args[0]["id"], job_id)

        current["status"] = "running"
        status = self.client.get(f"/api/training-jobs/{job_id}/status")
        self.assertEqual(status.status_code, 200)
        self.assertEqual(status.json()["log_tail"], "training output")
        self.assertEqual(
            self.client.delete(f"/api/training-jobs/{job_id}", headers=headers).status_code,
            409,
        )
        current["status"] = "completed"
        self.assertEqual(
            self.client.delete(f"/api/training-jobs/{job_id}", headers=headers).status_code,
            200,
        )

    def test_prompt_test_uses_saved_prompt_and_reports_exact_receipt(self):
        login = self.login()
        headers = {"X-CSRF-Token": login.json()["csrf_token"]}
        prompt_text = "follow this exact test prompt"
        saved = self.client.post(
            "/api/llm/settings",
            headers=headers,
            json={
                "enabled": False,
                "endpoint": "http://127.0.0.1:11434/api/chat",
                "model": "qwen2.5:0.5b",
                "trigger_mode": "mention_or_reply",
                "system_prompt": prompt_text,
                "cooldown_seconds": 15,
                "max_chars": 200,
                "style_filter_enabled": False,
            },
        )
        self.assertEqual(saved.status_code, 200)
        with patch(
            "dashboard.LocalOllamaProvider.create_reply",
            new=AsyncMock(return_value="Raw answer! ||| Second answer."),
        ):
            result = self.client.post(
                "/api/llm/prompt-test", headers=headers, json={"message": "hello"}
            )
        self.assertEqual(result.status_code, 200)
        payload = result.json()
        self.assertEqual(payload["raw_reply"], "Raw answer! ||| Second answer.")
        self.assertEqual(payload["final_replies"], ["raw answer", "second answer"])
        self.assertEqual(
            payload["prompt_receipt"]["sha256"],
            hashlib.sha256(prompt_text.encode("utf-8")).hexdigest(),
        )


if __name__ == "__main__":
    unittest.main()
