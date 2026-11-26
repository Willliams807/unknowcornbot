import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from telegram.error import Forbidden, NetworkError

from reliable_delivery import ReliableDeliveryWorker
from storage import SQLiteStore


class OutboxStorageTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        self.store = SQLiteStore(root / "bot.sqlite3", root / "targets.json", None)

    def tearDown(self):
        self.temporary.cleanup()

    def enqueue(self, part_index=0, group_key="group"):
        return self.store.enqueue_outbox(
            chat_id=-1001,
            reply_message_id=77,
            message_thread_id=None,
            text=f"reply-{part_index}",
            group_key=group_key,
            part_index=part_index,
        )

    def test_pending_entry_survives_store_restart_and_completes(self):
        item_id = self.enqueue()
        root = Path(self.temporary.name)
        restarted = SQLiteStore(root / "bot.sqlite3", root / "targets.json", None)
        item = restarted.claim_due_outbox()
        self.assertEqual(item["id"], item_id)
        restarted.complete_outbox(item_id, 999)
        summary = restarted.outbox_summary()
        self.assertEqual(summary["sent"], 1)
        self.assertEqual(summary["recent"][0]["telegram_message_id"], 999)

    def test_parts_are_claimed_in_order(self):
        first = self.enqueue(0)
        second = self.enqueue(1)
        self.assertEqual(self.store.claim_due_outbox()["id"], first)
        self.assertIsNone(self.store.claim_due_outbox())
        self.store.complete_outbox(first, 1)
        self.assertEqual(self.store.claim_due_outbox()["id"], second)

    def test_retry_and_manual_failed_retry(self):
        item_id = self.enqueue()
        self.store.claim_due_outbox()
        self.store.retry_outbox(item_id, "NetworkError", "down", delay_seconds=30)
        self.assertEqual(self.store.outbox_summary()["retry_wait"], 1)
        self.store.fail_outbox(item_id, "Forbidden", "removed")
        self.assertEqual(self.store.retry_failed_outbox(), 1)
        self.assertEqual(self.store.outbox_summary()["pending"], 1)

    def test_same_source_part_is_idempotent(self):
        first = self.enqueue(0, "-1001:123")
        duplicate = self.store.enqueue_outbox(
            chat_id=-1001,
            reply_message_id=123,
            message_thread_id=None,
            text="different text must not create a second row",
            group_key="-1001:123",
            part_index=0,
        )
        self.assertEqual(duplicate, first)
        self.assertEqual(self.store.outbox_summary()["pending"], 1)

    def test_llm_source_claim_deduplicates_and_keeps_tenth_ordinal(self):
        for index in range(1, 10):
            ordinal, claimed = self.store.claim_llm_reply_source(f"chat:{index}")
            self.assertEqual(ordinal, index)
            self.assertTrue(claimed)
            self.store.complete_llm_reply_source(f"chat:{index}")
        ordinal, claimed = self.store.claim_llm_reply_source("chat:10")
        self.assertEqual((ordinal, claimed), (10, True))
        self.store.complete_llm_reply_source("chat:10")
        self.assertEqual(
            self.store.claim_llm_reply_source("chat:10"), (10, False)
        )

    def test_legacy_messages_are_deduplicated_after_upgrade_without_deleting_rows(self):
        self.enqueue(0, "old-random-group")
        root = Path(self.temporary.name)
        restarted = SQLiteStore(root / "bot.sqlite3", root / "targets.json", None)
        self.assertEqual(restarted.claim_llm_reply_source("llm:-1001:77"), (1, False))
        self.assertEqual(restarted.outbox_summary()["pending"], 1)

    def test_recent_reply_texts_survive_restart_and_are_scoped_to_chat(self):
        for index in range(12):
            self.store.enqueue_outbox(
                chat_id=-1001, reply_message_id=index, text=f"answer {index}",
                group_key=f"llm:-1001:{index}", part_index=0,
            )
        self.store.enqueue_outbox(
            chat_id=-2002, text="other chat", group_key="other-chat", part_index=0,
        )
        root = Path(self.temporary.name)
        restarted = SQLiteStore(root / "bot.sqlite3", root / "targets.json", None)
        self.assertEqual(restarted.recent_llm_reply_texts(-1001), [f"answer {i}" for i in range(2, 12)])
        self.assertEqual(restarted.recent_llm_reply_texts(-2002), ["other chat"])

    def test_reply_batch_is_atomic_and_survives_restart(self):
        self.store.claim_llm_reply_source("llm:-1001:88")
        with self.store._connect() as connection:
            connection.execute(
                "CREATE TRIGGER fail_part BEFORE INSERT ON telegram_outbox "
                "WHEN NEW.part_index = 1 BEGIN SELECT RAISE(ABORT, 'test'); END"
            )
        with self.assertRaises(Exception):
            self.store.enqueue_llm_reply_batch(
                source_key="llm:-1001:88", chat_id=-1001,
                reply_message_id=88, replies=["first", "second"],
            )
        self.assertEqual(self.store.outbox_summary()["pending"], 0)
        with self.store._connect() as connection:
            connection.execute("DROP TRIGGER fail_part")
        ids = self.store.enqueue_llm_reply_batch(
            source_key="llm:-1001:88", chat_id=-1001,
            reply_message_id=88, replies=["first", "second"],
        )
        self.assertEqual(len(ids), 2)
        root = Path(self.temporary.name)
        restarted = SQLiteStore(root / "bot.sqlite3", root / "targets.json", None)
        self.assertEqual(restarted.claim_llm_reply_source("llm:-1001:88"), (1, False))
        self.assertEqual(restarted.outbox_summary()["pending"], 2)


class ReliableDeliveryWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        self.store = SQLiteStore(root / "bot.sqlite3", root / "targets.json", None)
        self.bot = SimpleNamespace(send_message=AsyncMock())
        self.worker = ReliableDeliveryWorker(self.store, self.bot, poll_seconds=0.01)

    async def asyncTearDown(self):
        self.temporary.cleanup()

    def enqueue(self):
        return self.store.enqueue_outbox(
            chat_id=-1001,
            reply_message_id=22,
            text="hello",
            group_key="one",
            part_index=0,
        )

    async def test_success_marks_entry_sent(self):
        self.enqueue()
        self.bot.send_message.return_value = SimpleNamespace(message_id=321)
        self.assertTrue(await self.worker.deliver_one())
        summary = self.store.outbox_summary()
        self.assertEqual(summary["sent"], 1)
        kwargs = self.bot.send_message.await_args.kwargs
        self.assertTrue(kwargs["reply_parameters"].allow_sending_without_reply)

    async def test_network_error_is_retained_for_retry(self):
        self.enqueue()
        self.bot.send_message.side_effect = NetworkError("offline")
        self.assertTrue(await self.worker.deliver_one())
        summary = self.store.outbox_summary()
        self.assertEqual(summary["retry_wait"], 1)
        self.assertEqual(summary["recent"][0]["last_error_type"], "NetworkError")

    async def test_forbidden_becomes_visible_permanent_failure(self):
        self.enqueue()
        self.bot.send_message.side_effect = Forbidden("removed")
        self.assertTrue(await self.worker.deliver_one())
        summary = self.store.outbox_summary()
        self.assertEqual(summary["failed"], 1)
        self.assertEqual(summary["recent"][0]["last_error_type"], "Forbidden")


if __name__ == "__main__":
    unittest.main()
