"""Telegram long-polling bot and its authenticated web control panel."""

from __future__ import annotations

import asyncio
import math
import logging
import os
import re
import sqlite3
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI
from telegram import Message, Update
from telegram.ext import (
    Application,
    ChatMemberHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    TypeHandler,
    filters,
)

from app_paths import APP_ROOT, resolve_app_path
from dashboard import create_dashboard_app
from extensions import (
    AsyncReplyProvider,
    ClownReplyProvider,
    LocalOllamaProvider,
    ReplyContext,
    enforce_unk_style,
    finalize_llm_replies,
    split_unk_replies,
)
from status_codes import (
    CODE_ADD_OK,
    CODE_ALREADY_EXISTS,
    CODE_BOT_TARGET,
    CODE_HELP,
    CODE_LLM_ADD_OK,
    CODE_LLM_ALREADY_EXISTS,
    CODE_LLM_LIST_EMPTY,
    CODE_LLM_LIST_NONEMPTY,
    CODE_LLM_REMOVE_OK,
    CODE_LIST_EMPTY,
    CODE_LIST_NONEMPTY,
    CODE_NO_REPLY,
    CODE_NOT_FOUND,
    CODE_REMOVE_OK,
    CODE_STORAGE_ERROR,
    CODE_TARGET_LIMIT,
    CODE_UNAUTHORIZED,
    CODE_WRONG_CHAT,
)
from storage import SQLiteStore, StoreError, TargetLimitError

LOGGER = logging.getLogger("unknowcornbot")
DEFAULT_TARGETS_FILE = APP_ROOT / "data" / "targets.json"
DEFAULT_DATABASE_PATH = APP_ROOT / "data" / "bot.sqlite3"
CLOWN_REACTION = "🤡"


@dataclass(frozen=True)
class Settings:
    token: str
    admin_user_ids: frozenset[int]
    initial_target_chat_id: int | None
    database_path: Path
    legacy_targets_path: Path
    dashboard_password: str
    dashboard_session_secret: str
    dashboard_cookie_secure: bool
    host: str
    port: int


def parse_id_list(value: str) -> frozenset[int]:
    ids: set[int] = set()
    for part in value.split(","):
        part = part.strip()
        if part:
            try:
                ids.add(int(part))
            except ValueError as exc:
                raise ValueError("ADMIN_USER_IDS must be comma-separated numeric IDs") from exc
    return frozenset(ids)


def parse_bool(value: str, default: bool = False) -> bool:
    if not value.strip():
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def load_settings() -> Settings:
    # A frozen EXE can be launched from an arbitrary working directory. Keep
    # secrets and writable state next to the executable instead of in CWD or
    # PyInstaller's temporary extraction directory.
    load_dotenv(APP_ROOT / ".env")
    token = os.getenv("BOT_TOKEN", "").strip()
    if not token:
        raise RuntimeError("BOT_TOKEN is missing. Configure the existing BotFather token in .env.")
    admins = parse_id_list(os.getenv("ADMIN_USER_IDS", ""))
    chat_value = os.getenv("TARGET_CHAT_ID", "").strip()
    try:
        initial_target_chat_id = int(chat_value) if chat_value else None
    except ValueError as exc:
        raise RuntimeError("TARGET_CHAT_ID must be a numeric Telegram chat ID or empty.") from exc
    database_path = resolve_app_path(os.getenv("DATABASE_PATH"), DEFAULT_DATABASE_PATH)
    legacy_targets_path = resolve_app_path(
        os.getenv("TARGETS_FILE"), DEFAULT_TARGETS_FILE
    )
    dashboard_password = os.getenv("DASHBOARD_PASSWORD", "")
    session_secret = os.getenv("DASHBOARD_SESSION_SECRET", "")
    host = os.getenv("HOST", "127.0.0.1").strip() or "127.0.0.1"
    try:
        port = int(os.getenv("PORT", "8000"))
    except ValueError as exc:
        raise RuntimeError("PORT must be a number.") from exc
    if not 1 <= port <= 65535:
        raise RuntimeError("PORT must be between 1 and 65535.")
    cookie_secure = parse_bool(os.getenv("DASHBOARD_COOKIE_SECURE", ""))
    if dashboard_password and not session_secret:
        raise RuntimeError("Set DASHBOARD_SESSION_SECRET when DASHBOARD_PASSWORD is configured.")
    if host not in {"127.0.0.1", "localhost", "::1"} and not dashboard_password:
        raise RuntimeError("A dashboard password is required when HOST is publicly reachable.")
    if host not in {"127.0.0.1", "localhost", "::1"} and not cookie_secure:
        raise RuntimeError("Set DASHBOARD_COOKIE_SECURE=true when HOST is publicly reachable.")
    return Settings(
        token=token,
        admin_user_ids=admins,
        initial_target_chat_id=initial_target_chat_id,
        database_path=database_path,
        legacy_targets_path=legacy_targets_path,
        dashboard_password=dashboard_password,
        dashboard_session_secret=session_secret,
        dashboard_cookie_secure=cookie_secure,
        host=host,
        port=port,
    )


def display_name(user: Any) -> str:
    name = " ".join(part for part in (user.first_name, user.last_name) if part)
    return name or (f"@{user.username}" if user.username else "Unnamed user")


def is_regular_non_command(message: Message) -> bool:
    text = getattr(message, "text", None)
    caption = getattr(message, "caption", None)
    if text and text.startswith("/"):
        return False
    if caption and caption.startswith("/"):
        return False
    return bool(text or caption or getattr(message, "effective_attachment", None) is not None)


def should_reply(message: Any, target_ids: set[int] | frozenset[int], bot_id: int) -> bool:
    sender = getattr(message, "from_user", None)
    # A message attributed to a chat (anonymous admin/channel identity) is not
    # a reliably identifiable Telegram user.  Never use it for an allowlist.
    if getattr(message, "sender_chat", None) is not None:
        return False
    if sender is None or sender.id == bot_id or getattr(sender, "is_bot", False):
        return False
    if sender.id not in target_ids or not is_regular_non_command(message):
        return False
    return True


def should_llm_respond(
    message: Any,
    bot_id: int,
    bot_username: str | None,
    trigger_mode: str,
    target_ids: set[int] | frozenset[int] = frozenset(),
) -> bool:
    sender = getattr(message, "from_user", None)
    if getattr(message, "sender_chat", None) is not None:
        return False
    if sender is None or sender.id == bot_id or getattr(sender, "is_bot", False):
        return False
    if not is_regular_non_command(message):
        return False
    content = getattr(message, "text", None) or getattr(message, "caption", None)
    targeted = sender.id in target_ids
    replied = getattr(message, "reply_to_message", None)
    replied_user = getattr(replied, "from_user", None)
    replied_to_bot = replied_user is not None and replied_user.id == bot_id
    # Target-only and all-messages modes also support media/sticker messages
    # without captions.  Mention/reply mode needs text unless it is a reply to
    # the bot (handled below).
    if not content and trigger_mode == "mention_or_reply" and not replied_to_bot:
        return False
    if trigger_mode == "targets_only":
        return targeted
    if trigger_mode == "all_messages":
        return True
    if replied_to_bot:
        return True
    mentioned_or_replied = bool(
        (replied_user is not None and replied_user.id == bot_id)
        or (content and bot_username and f"@{bot_username}".lower() in content.lower())
    )
    if trigger_mode == "mention_reply_or_targets":
        return targeted or mentioned_or_replied
    return mentioned_or_replied


def clean_llm_prompt(content: str, bot_username: str | None) -> str:
    if not bot_username:
        return content.strip()
    return re.sub(
        rf"@{re.escape(bot_username)}\b", "", content, flags=re.IGNORECASE
    ).strip()


def is_admin(user_id: int | None, admin_user_ids: frozenset[int]) -> bool:
    return user_id is not None and user_id in admin_user_ids


async def reply_value(update: Update, value: int | str) -> None:
    message = update.effective_message
    if message:
        await message.reply_text(str(value))


def runtime_store(context: ContextTypes.DEFAULT_TYPE) -> SQLiteStore:
    return context.application.bot_data["store"]


async def authorized(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    sender = update.effective_user
    if is_admin(
        sender.id if sender else None,
        context.application.bot_data["settings"].admin_user_ids,
    ):
        return True
    await reply_value(update, CODE_UNAUTHORIZED)
    return False


def command_in_active_chat(update: Update, store: SQLiteStore) -> bool:
    chat = update.effective_chat
    active_id = store.runtime_settings()["active_chat_id"]
    return bool(chat and active_id is not None and chat.id == active_id)


async def command_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await reply_value(update, CODE_HELP)


async def command_myid(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    await reply_value(update, user.id if user else CODE_NOT_FOUND)


async def command_chatid(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    await reply_value(update, chat.id if chat else CODE_NOT_FOUND)


async def command_add(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorized(update, context):
        return
    store = runtime_store(context)
    if not command_in_active_chat(update, store):
        await reply_value(update, CODE_WRONG_CHAT)
        return
    message = update.effective_message
    target_message = message.reply_to_message if message else None
    if target_message is None:
        await reply_value(update, CODE_NO_REPLY)
        return
    target_user = target_message.from_user
    if getattr(target_message, "sender_chat", None) is not None or target_user is None:
        await reply_value(update, CODE_NOT_FOUND)
        return
    if getattr(target_user, "is_bot", False) or target_user.id == context.bot.id:
        await reply_value(update, CODE_BOT_TARGET)
        return
    try:
        added = store.add_target(target_user.id, display_name(target_user))
    except TargetLimitError:
        await reply_value(update, CODE_TARGET_LIMIT)
        return
    except (StoreError, sqlite3.Error, OSError):
        LOGGER.exception("Target storage failed during add")
        await reply_value(update, CODE_STORAGE_ERROR)
        return
    await reply_value(update, CODE_ADD_OK if added else CODE_ALREADY_EXISTS)


async def command_remove(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorized(update, context):
        return
    store = runtime_store(context)
    if not command_in_active_chat(update, store):
        await reply_value(update, CODE_WRONG_CHAT)
        return
    message = update.effective_message
    target_message = message.reply_to_message if message else None
    if target_message is None:
        await reply_value(update, CODE_NO_REPLY)
        return
    target_user = target_message.from_user
    if getattr(target_message, "sender_chat", None) is not None or target_user is None:
        await reply_value(update, CODE_NOT_FOUND)
        return
    if getattr(target_user, "is_bot", False) or target_user.id == context.bot.id:
        await reply_value(update, CODE_BOT_TARGET)
        return
    try:
        removed = store.remove_target(target_user.id)
    except (StoreError, sqlite3.Error, OSError):
        LOGGER.exception("Target storage failed during remove")
        await reply_value(update, CODE_STORAGE_ERROR)
        return
    await reply_value(update, CODE_REMOVE_OK if removed else CODE_NOT_FOUND)


async def command_add_llm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorized(update, context):
        return
    store = runtime_store(context)
    if not command_in_active_chat(update, store):
        await reply_value(update, CODE_WRONG_CHAT)
        return
    message = update.effective_message
    target_message = message.reply_to_message if message else None
    if target_message is None:
        await reply_value(update, CODE_NO_REPLY)
        return
    target_user = target_message.from_user
    if getattr(target_message, "sender_chat", None) is not None or target_user is None:
        await reply_value(update, CODE_NOT_FOUND)
        return
    if getattr(target_user, "is_bot", False) or target_user.id == context.bot.id:
        await reply_value(update, CODE_BOT_TARGET)
        return
    try:
        added = store.add_llm_target(target_user.id, display_name(target_user))
    except TargetLimitError:
        await reply_value(update, CODE_TARGET_LIMIT)
        return
    except (StoreError, sqlite3.Error, OSError):
        LOGGER.exception("LLM target storage failed during add")
        await reply_value(update, CODE_STORAGE_ERROR)
        return
    await reply_value(update, CODE_LLM_ADD_OK if added else CODE_LLM_ALREADY_EXISTS)


async def command_remove_llm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorized(update, context):
        return
    store = runtime_store(context)
    if not command_in_active_chat(update, store):
        await reply_value(update, CODE_WRONG_CHAT)
        return
    message = update.effective_message
    target_message = message.reply_to_message if message else None
    if target_message is None:
        await reply_value(update, CODE_NO_REPLY)
        return
    target_user = target_message.from_user
    if getattr(target_message, "sender_chat", None) is not None or target_user is None:
        await reply_value(update, CODE_NOT_FOUND)
        return
    if getattr(target_user, "is_bot", False) or target_user.id == context.bot.id:
        await reply_value(update, CODE_BOT_TARGET)
        return
    try:
        removed = store.remove_llm_target(target_user.id)
    except (StoreError, sqlite3.Error, OSError):
        LOGGER.exception("LLM target storage failed during remove")
        await reply_value(update, CODE_STORAGE_ERROR)
        return
    await reply_value(update, CODE_LLM_REMOVE_OK if removed else CODE_NOT_FOUND)


async def command_list_llm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorized(update, context):
        return
    store = runtime_store(context)
    if not command_in_active_chat(update, store):
        await reply_value(update, CODE_WRONG_CHAT)
        return
    try:
        targets = store.llm_targets()
    except (StoreError, sqlite3.Error, OSError):
        LOGGER.exception("LLM target storage failed during list")
        await reply_value(update, CODE_STORAGE_ERROR)
        return
    await reply_value(update, CODE_LLM_LIST_NONEMPTY if targets else CODE_LLM_LIST_EMPTY)


async def command_list(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorized(update, context):
        return
    store = runtime_store(context)
    if not command_in_active_chat(update, store):
        await reply_value(update, CODE_WRONG_CHAT)
        return
    try:
        targets = store.targets()
    except (StoreError, sqlite3.Error, OSError):
        LOGGER.exception("Target storage failed during list")
        await reply_value(update, CODE_STORAGE_ERROR)
        return
    await reply_value(update, CODE_LIST_NONEMPTY if targets else CODE_LIST_EMPTY)


async def observe_update(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    membership = update.my_chat_member
    store = runtime_store(context)
    observed_ids: set[int] = context.application.bot_data["observed_chat_ids"]
    if membership:
        chat = membership.chat
        new_member = membership.new_chat_member
        status = new_member.status
        if status == "restricted" and not getattr(new_member, "is_member", True):
            status = "left"
        store.observe_chat(
            chat.id,
            chat.title or str(chat.id),
            chat.type,
            member_status=status,
            can_send_messages=getattr(new_member, "can_send_messages", None),
        )
        observed_ids.add(chat.id)
        return
    chat = update.effective_chat
    if chat and chat.type in {"group", "supergroup"} and chat.id not in observed_ids:
        store.observe_chat(chat.id, chat.title or str(chat.id), chat.type, member_status="observed")
        observed_ids.add(chat.id)


async def on_my_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await observe_update(update, context)


def message_type(message: Message) -> str:
    if getattr(message, "text", None):
        return "text"
    if getattr(message, "photo", None):
        return "photo"
    if getattr(message, "sticker", None):
        return "sticker"
    if getattr(message, "video", None):
        return "video"
    if getattr(message, "document", None):
        return "document"
    if getattr(message, "voice", None):
        return "voice"
    if getattr(message, "audio", None):
        return "audio"
    if getattr(message, "animation", None):
        return "animation"
    if getattr(message, "caption", None):
        return "captioned_media"
    return "attachment"


async def add_clown_reaction(message: Message) -> bool:
    """Add a native Telegram reaction without using the reply cooldown."""
    set_reaction = getattr(message, "set_reaction", None)
    if not callable(set_reaction):
        LOGGER.warning("Telegram message object does not support native reactions")
        return False
    try:
        await set_reaction(CLOWN_REACTION)
        return True
    except Exception as exc:
        # Reaction permissions/API support are independent from reply permissions.
        LOGGER.warning(
            "Native reaction failed (chat_id=%s, message_id=%s, error_type=%s)",
            getattr(message, "chat_id", None),
            getattr(message, "message_id", None),
            type(exc).__name__,
        )
        return False


async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    chat = update.effective_chat
    if not message or not chat:
        return
    store: SQLiteStore = context.application.bot_data["store"]
    settings = store.runtime_settings()
    if chat.id != settings["active_chat_id"]:
        return
    targets = store.targets()
    llm_targets = store.llm_targets()
    sender = message.from_user
    sender_id = sender.id if sender else None
    clown_targeted = bool(
        settings["auto_reply_enabled"]
        and should_reply(message, set(targets), context.bot.id)
    )
    llm = store.llm_settings()
    llm_candidate = bool(
        llm["enabled"]
        and should_llm_respond(
            message,
            context.bot.id,
            getattr(context.bot, "username", None),
            str(llm["trigger_mode"]),
            set(llm_targets),
        )
    )
    llm_cooldown = store.llm_cooldown_remaining() if llm_candidate else 0.0
    llm_triggered = llm_candidate and llm_cooldown <= 0
    llm_source_key: str | None = None
    llm_reply_ordinal: int | None = None
    if llm_triggered:
        source_message_id = getattr(message, "message_id", None)
        if source_message_id is not None:
            llm_source_key = f"llm:{chat.id}:{source_message_id}"
        else:
            update_id = getattr(update, "update_id", None)
            llm_source_key = f"llm:update:{update_id}" if update_id is not None else None
        if llm_source_key is not None:
            llm_reply_ordinal, claimed = store.claim_llm_reply_source(llm_source_key)
            if not claimed:
                return
    if llm_candidate and llm_cooldown > 0:
        store.record_llm_generation_status(
            "cooldown",
            chat_id=chat.id,
            user_id=sender_id,
            detail=f"{math.ceil(llm_cooldown)}s_remaining",
        )
    if not clown_targeted and not llm_triggered:
        return
    if sender is None:
        return
    prompt = clean_llm_prompt(
        getattr(message, "text", None) or getattr(message, "caption", None) or "",
        getattr(context.bot, "username", None),
    )
    if not prompt and llm_triggered:
        prompt = f"[sender sent a {message_type(message)} message]"
    reply_context = ReplyContext(
        chat_id=chat.id,
        user_id=sender.id,
        display_name=display_name(sender),
        text=prompt,
        message_type=message_type(message),
    )

    # The original clown text reply remains independent from the LLM path.
    if clown_targeted:
        # Native reaction deliberately ignores the clown text cooldown.
        await add_clown_reaction(message)
    if clown_targeted and store.cooldown_remaining() <= 0:
        provider: AsyncReplyProvider = context.application.bot_data["reply_provider"]
        response = await provider.create_reply(reply_context)
        if response is not None:
            try:
                await message.reply_text(response)
                store.record_successful_reply(time.time())
            except Exception as exc:
                LOGGER.error(
                    "Automatic clown reply failed (chat_id=%s, error_type=%s)",
                    chat.id,
                    type(exc).__name__,
                )

    if llm_triggered and reply_context.text:
        histories: dict[int, list[dict[str, str]]] = context.application.bot_data.setdefault(
            "llm_history", {}
        )
        history = histories.setdefault(chat.id, [])
        store.record_llm_generation_status(
            "generating", chat_id=chat.id, user_id=sender.id
        )
        phase = "ollama_generation"
        try:
            llm_provider = LocalOllamaProvider(
                endpoint=str(llm["endpoint"]),
                model=str(llm["model"]),
                system_prompt=str(llm["system_prompt"]),
                max_chars=int(llm["max_chars"]),
                history=history,
                recent_replies=store.recent_llm_reply_texts(chat.id, limit=10),
                examples=store.training_samples(selected_only=True)[:2],
            )
            add_second_reply = bool(llm_reply_ordinal and llm_reply_ordinal % 10 == 0)
            llm_response = await llm_provider.create_reply(
                reply_context, extra_reply=add_second_reply
            )
            if llm_response:
                llm_replies = finalize_llm_replies(
                    llm_response,
                    bool(llm["style_filter_enabled"]),
                    allow_multiple=add_second_reply,
                )
                if not llm_replies:
                    store.record_llm_generation_status(
                        "skipped",
                        chat_id=chat.id,
                        user_id=sender.id,
                        detail="output_filter_returned_no_reply",
                    )
                    if llm_source_key is not None:
                        store.release_llm_reply_source(llm_source_key)
                    return
                phase = "outbox_enqueue"
                source_message_id = getattr(message, "message_id", None)
                group_key = (
                    llm_source_key
                    or f"llm:{chat.id}:transient:{time.time_ns()}"
                )
                store.enqueue_llm_reply_batch(
                    source_key=group_key, chat_id=chat.id, replies=llm_replies,
                    reply_message_id=source_message_id,
                    message_thread_id=getattr(message, "message_thread_id", None),
                )
                delivery_worker = context.application.bot_data.get("delivery_worker")
                if delivery_worker is not None:
                    delivery_worker.wake()
                # A generated reply has exactly one transport owner: the outbox
                # worker. Missing registration must NEVER cause a direct send,
                # because an active worker may already be delivering this row.
                store.record_successful_llm_reply(time.time())
                store.record_llm_generation_status(
                    "queued",
                    chat_id=chat.id,
                    user_id=sender.id,
                    detail="reliable_delivery_queue",
                )
                history.extend(
                    [
                        {
                            "role": "user",
                            "content": f"{reply_context.display_name}: {reply_context.text}",
                        },
                        {"role": "assistant", "content": " ||| ".join(llm_replies)},
                    ]
                )
                del history[:-8]
            else:
                store.record_llm_generation_status(
                    "skipped",
                    chat_id=chat.id,
                    user_id=sender.id,
                    detail="model_returned_empty_reply",
                )
                if llm_source_key is not None:
                    store.release_llm_reply_source(llm_source_key)
        except Exception as exc:
            if llm_source_key is not None:
                store.release_llm_reply_source(llm_source_key)
            store.record_llm_generation_status(
                "failed",
                chat_id=chat.id,
                user_id=sender.id,
                error_type=type(exc).__name__,
                detail=phase,
            )
            LOGGER.warning(
                "Local LLM reply failed; clown features remain active "
                "(chat_id=%s, error_type=%s)",
                chat.id,
                type(exc).__name__,
            )


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    if context.error:
        LOGGER.error("Telegram update failed (error_type=%s)", type(context.error).__name__)


def build_telegram_application(settings: Settings, store: SQLiteStore) -> Application:
    application = Application.builder().token(settings.token).concurrent_updates(False).build()
    application.bot_data["settings"] = settings
    application.bot_data["store"] = store
    application.bot_data["reply_provider"] = ClownReplyProvider()
    application.bot_data["llm_history"] = {}
    application.bot_data["observed_chat_ids"] = {chat["chat_id"] for chat in store.chats()}
    application.add_handler(TypeHandler(Update, observe_update), group=-1)
    application.add_handler(CommandHandler("addclown", command_add))
    application.add_handler(CommandHandler("removeclown", command_remove))
    application.add_handler(CommandHandler("addllm", command_add_llm))
    application.add_handler(CommandHandler("removellm", command_remove_llm))
    application.add_handler(CommandHandler("listllm", command_list_llm))
    application.add_handler(CommandHandler("listclowns", command_list))
    application.add_handler(CommandHandler("clownhelp", command_help))
    application.add_handler(CommandHandler("myid", command_myid))
    application.add_handler(CommandHandler("chatid", command_chatid))
    application.add_handler(MessageHandler(filters.ALL, on_message))
    application.add_error_handler(on_error)
    return application


def build_hosted_app(settings: Settings, store: SQLiteStore, telegram_app: Application) -> FastAPI:
    web_app = create_dashboard_app(
        store=store,
        password=settings.dashboard_password,
        session_secret=settings.dashboard_session_secret,
        cookie_secure=settings.dashboard_cookie_secure,
        telegram_application=telegram_app,
    )
    return web_app


def main() -> None:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    try:
        settings = load_settings()
        store = SQLiteStore(
            settings.database_path,
            settings.legacy_targets_path,
            settings.initial_target_chat_id,
        )
        telegram_app = build_telegram_application(settings, store)
        hosted_app = build_hosted_app(settings, store, telegram_app)
    except (RuntimeError, ValueError, StoreError) as exc:
        raise SystemExit(str(exc)) from exc
    if not settings.admin_user_ids:
        LOGGER.warning("ADMIN_USER_IDS is empty; Telegram management commands will return 401.")
    if not settings.dashboard_password:
        LOGGER.warning("Dashboard disabled until DASHBOARD_PASSWORD and DASHBOARD_SESSION_SECRET are set.")
    LOGGER.info("Starting @UnknowCornbot Bot API polling and dashboard on %s:%s.", settings.host, settings.port)
    uvicorn.run(hosted_app, host=settings.host, port=settings.port, workers=1, proxy_headers=True)


if __name__ == "__main__":
    main()
