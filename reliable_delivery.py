"""Durable, at-least-once delivery for generated Telegram replies."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any

from telegram import ReplyParameters
from telegram.error import (
    BadRequest,
    ChatMigrated,
    Conflict,
    EndPointNotFound,
    Forbidden,
    InvalidToken,
    NetworkError,
    RetryAfter,
)


LOGGER = logging.getLogger("unknowcornbot.delivery")


def _retry_after_seconds(value: Any) -> float:
    if isinstance(value, timedelta):
        return max(1.0, value.total_seconds())
    try:
        return max(1.0, float(value))
    except (TypeError, ValueError):
        return 5.0


class ReliableDeliveryWorker:
    """Send SQLite outbox entries without blocking Telegram update handlers."""

    def __init__(self, store: Any, bot: Any, poll_seconds: float = 2.0) -> None:
        self.store = store
        self.bot = bot
        self.poll_seconds = max(0.25, float(poll_seconds))
        self._wake = asyncio.Event()

    def wake(self) -> None:
        self._wake.set()

    async def run(self) -> None:
        self.store.recover_outbox_leases()
        while True:
            delivered = await self.deliver_one()
            if delivered:
                continue
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=self.poll_seconds)
            except TimeoutError:
                pass

    async def deliver_one(self) -> bool:
        item = self.store.claim_due_outbox()
        if item is None:
            return False
        item_id = int(item["id"])
        kwargs: dict[str, Any] = {
            "chat_id": int(item["chat_id"]),
            "text": str(item["text"]),
        }
        reply_message_id = item.get("reply_message_id")
        if reply_message_id is not None:
            kwargs["reply_parameters"] = ReplyParameters(
                message_id=int(reply_message_id),
                allow_sending_without_reply=True,
            )
        thread_id = item.get("message_thread_id")
        if thread_id is not None:
            kwargs["message_thread_id"] = int(thread_id)
        try:
            sent = await self.bot.send_message(**kwargs)
        except RetryAfter as exc:
            self.store.retry_outbox(
                item_id,
                type(exc).__name__,
                "telegram_rate_limit",
                delay_seconds=_retry_after_seconds(exc.retry_after) + 1.0,
            )
        except ChatMigrated as exc:
            self.store.migrate_outbox_chat(item_id, int(exc.new_chat_id))
            self.store.retry_outbox(
                item_id, type(exc).__name__, "chat_migrated", delay_seconds=1.0
            )
        except (Forbidden, InvalidToken, BadRequest, EndPointNotFound, Conflict) as exc:
            self.store.fail_outbox(item_id, type(exc).__name__, str(exc)[:300])
            LOGGER.error(
                "Reliable Telegram delivery permanently failed "
                "(outbox_id=%s, error_type=%s)",
                item_id,
                type(exc).__name__,
            )
        except (NetworkError, OSError) as exc:
            self.store.retry_outbox(
                item_id, type(exc).__name__, str(exc)[:300]
            )
            LOGGER.warning(
                "Reliable Telegram delivery will retry "
                "(outbox_id=%s, error_type=%s)",
                item_id,
                type(exc).__name__,
            )
        except Exception as exc:
            # Unknown transport failures remain retryable. Operators can inspect
            # and stop them from the dashboard if Telegram never recovers.
            self.store.retry_outbox(
                item_id, type(exc).__name__, str(exc)[:300]
            )
            LOGGER.warning(
                "Reliable Telegram delivery hit an unexpected retryable error "
                "(outbox_id=%s, error_type=%s)",
                item_id,
                type(exc).__name__,
            )
        else:
            self.store.complete_outbox(item_id, getattr(sent, "message_id", None))
            LOGGER.info(
                "Outbox delivered (outbox_id=%s, source_message_id=%s, telegram_message_id=%s)",
                item_id, reply_message_id, getattr(sent, "message_id", None),
            )
        return True
