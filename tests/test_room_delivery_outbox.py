"""Persistent destination delivery state, without Discord network access."""
import tempfile
import unittest
from pathlib import Path

from translator_bot.db import LocalStore


class RoomDeliveryOutboxTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "state.sqlite3"
        self.store = LocalStore(self.path)
        self.store.initialize_sync()
        self.room = self.store.link_translation_channel_sync(1, 10, 20, "ko", 99)
        self.store.link_translation_channel_sync(1, 10, 30, "es", 99)

    def test_enqueue_snapshots_destinations_and_deduplicates(self):
        self.assertEqual(self.store.enqueue_room_deliveries_sync(1, 10, 100), 2)
        self.store.link_translation_channel_sync(1, 10, 40, "zh", 99)
        self.assertEqual(self.store.enqueue_room_deliveries_sync(1, 10, 100), 0)
        self.assertEqual([(d.destination_channel_id, d.language) for d in self.store.list_room_deliveries_sync()],
                         [(20, "ko"), (30, "es")])
        self.assertEqual(self.store.enqueue_room_deliveries_sync(1, 20, 101), 3)

    def test_destination_fifo_and_independent_other_channel(self):
        self.store.enqueue_room_deliveries_sync(1, 10, 101)
        self.store.enqueue_room_deliveries_sync(1, 10, 100)
        first = self.store.claim_room_delivery_sync(1, 20, 0)
        self.assertEqual(first.origin_message_id, 100)
        self.assertEqual(first.attempts, 1)
        self.assertIsNone(self.store.claim_room_delivery_sync(1, 20, 0))
        self.assertEqual(self.store.claim_room_delivery_sync(1, 30, 0).origin_message_id, 100)
        self.assertTrue(self.store.retry_room_delivery_sync(first.key, 10))
        self.assertIsNone(self.store.claim_room_delivery_sync(1, 20, 9))
        retry = self.store.claim_room_delivery_sync(1, 20, 10)
        self.assertEqual(retry.attempts, 2)
        self.assertTrue(self.store.confirm_room_delivery_sync(retry.key, [501]))
        self.assertEqual(self.store.claim_room_delivery_sync(1, 20, 10).origin_message_id, 101)

    def test_restart_quarantines_inflight_and_never_blindly_retries(self):
        self.store.enqueue_room_deliveries_sync(1, 10, 100)
        first = self.store.claim_room_delivery_sync(1, 20, 0)
        reopened = LocalStore(self.path)
        reopened.initialize_sync()
        self.assertEqual(reopened.recover_room_delivery_claims_sync(), 1)
        self.assertIsNone(reopened.claim_room_delivery_sync(1, 20, 1000))
        self.assertFalse(reopened.retry_room_delivery_sync(first.key, 1000))
        self.assertTrue(reopened.confirm_room_delivery_sync(first.key, [501, 502]))
        self.assertEqual([x.translated_message_id for x in reopened.get_bridge_message_links_sync(1, 10, 100)], [501, 502])
        self.assertEqual(reopened.enqueue_room_deliveries_sync(1, 10, 100), 0)

    def test_changed_language_invalidates_pending_scope(self):
        self.store.enqueue_room_deliveries_sync(1, 10, 100)
        self.store.set_translation_room_channel_language_sync(1, 20, "zh")
        self.assertIsNone(self.store.claim_room_delivery_sync(1, 20, 0))
        self.assertEqual([d.destination_channel_id for d in self.store.list_room_deliveries_sync()], [30])

    def test_relinked_destination_does_not_receive_old_work(self):
        self.store.enqueue_room_deliveries_sync(1, 10, 100)
        self.store.remove_translation_room_channel_sync(1, 20)
        self.store.link_translation_channel_sync(1, 40, 20, "ko", 99)
        self.assertIsNone(self.store.claim_room_delivery_sync(1, 20, 0))

    def test_deletion_cancels_pending_but_preserves_unresolved_claim(self):
        self.store.enqueue_room_deliveries_sync(1, 10, 100)
        claim = self.store.claim_room_delivery_sync(1, 20, 0)
        self.store.mark_pending_room_deletion_sync(1, 10, 100, False)
        self.assertEqual([d.key for d in self.store.list_room_deliveries_sync()], [claim.key])
        self.assertEqual(self.store.enqueue_room_deliveries_sync(1, 10, 100), 0)
        self.assertTrue(self.store.mark_room_delivery_uncertain_sync(claim.key))
        self.assertFalse(self.store.retry_room_delivery_sync(claim.key, 0))

    def test_confirmation_requires_verified_ids_and_is_atomic(self):
        self.store.enqueue_room_deliveries_sync(1, 10, 100)
        claim = self.store.claim_room_delivery_sync(1, 20, 0)
        for ids in ([], [501, 501]):
            with self.assertRaises(ValueError):
                self.store.confirm_room_delivery_sync(claim.key, ids)
        self.assertTrue(self.store.confirm_room_delivery_sync(claim.key, [501]))
        self.assertFalse(self.store.confirm_room_delivery_sync(claim.key, [501]))
        self.assertEqual(len(self.store.get_bridge_message_links_sync(1, 10, 100)), 1)
