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
        self.store.prepare_room_delivery_parts_sync(first.key, 2)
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

    def test_ready_heads_and_exact_claim_prevent_wrong_message_send(self):
        self.store.enqueue_room_deliveries_sync(1, 10, 101)
        later = self.store.ready_room_deliveries_sync(0)[0]
        self.store.enqueue_room_deliveries_sync(1, 10, 100)
        self.assertIsNone(self.store.claim_room_delivery_sync(1, 20, 0, later.key))
        ready = self.store.ready_room_deliveries_sync(0)
        self.assertEqual([d.origin_message_id for d in ready], [100, 100])

    def test_unsent_backoff_does_not_claim_or_block_other_destination(self):
        self.store.enqueue_room_deliveries_sync(1, 10, 100)
        key = (1, 10, 100, 20)
        self.assertTrue(self.store.defer_room_delivery_sync(key, 10))
        self.assertEqual([d.destination_channel_id for d in self.store.ready_room_deliveries_sync(10)], [30])
        self.assertEqual(len(self.store.ready_room_deliveries_sync(11)), 2)
        self.assertEqual(self.store.list_room_deliveries_sync()[0].state, "pending")

    def test_claim_scope_checks_revision_and_deletion(self):
        self.store.enqueue_room_deliveries_sync(1, 10, 100)
        delivery = self.store.claim_room_delivery_sync(1, 20, 0)
        self.assertTrue(self.store.room_delivery_scope_active_sync(delivery))
        self.store.set_translation_room_channel_language_sync(1, 20, "es")
        self.assertFalse(self.store.room_delivery_scope_active_sync(delivery))
        self.assertTrue(self.store.cancel_pending_room_deliveries_sync(delivery.key[:3]))
        self.assertEqual([d.key for d in self.store.list_room_deliveries_sync()], [delivery.key])

    def test_mapped_completion_requires_link_and_current_claim(self):
        self.store.enqueue_room_deliveries_sync(1, 10, 100)
        delivery = self.store.claim_room_delivery_sync(1, 20, 0)
        self.assertFalse(self.store.finish_mapped_room_delivery_sync(delivery.key))
        self.assertTrue(self.store.prepare_room_delivery_parts_sync(delivery.key, 1))
        self.assertTrue(self.store.acknowledge_room_delivery_part_sync(delivery.key, 0, 501))
        self.assertTrue(self.store.finish_mapped_room_delivery_sync(delivery.key))
        self.assertEqual([d.destination_channel_id for d in self.store.list_room_deliveries_sync()], [30])

    def test_disabled_guild_does_not_fill_ready_head_limit(self):
        from translator_bot.db import GuildSettings
        self.store.enqueue_room_deliveries_sync(1, 10, 100)
        self.store.link_translation_channel_sync(2, 110, 120, "ko", 99)
        self.store.enqueue_room_deliveries_sync(2, 110, 101)
        self.store.upsert_guild_sync(GuildSettings(guild_id=1, enabled=False))
        ready = self.store.ready_room_deliveries_sync(0, limit=1)
        self.assertEqual([delivery.guild_id for delivery in ready], [2])

    def test_partial_receipts_survive_restart_and_block_completion(self):
        self.store.enqueue_room_deliveries_sync(1, 10, 100)
        claim = self.store.claim_room_delivery_sync(1, 20, 0)
        self.assertTrue(self.store.prepare_room_delivery_parts_sync(claim.key, 2))
        self.assertTrue(self.store.acknowledge_room_delivery_part_sync(claim.key, 0, 501))
        self.assertFalse(self.store.acknowledge_room_delivery_part_sync(claim.key, 0, 999))
        self.assertFalse(self.store.retry_room_delivery_sync(claim.key, 10))
        reopened = LocalStore(self.path)
        reopened.initialize_sync()
        reopened.recover_room_delivery_claims_sync()
        self.assertFalse(reopened.finish_mapped_room_delivery_sync(claim.key))
        self.assertEqual(reopened.get_bridge_origin_for_translated_sync(1, 501).origin_message_id, 100)

    def test_fully_acknowledged_claim_can_finish_after_restart(self):
        self.store.enqueue_room_deliveries_sync(1, 10, 100)
        claim = self.store.claim_room_delivery_sync(1, 20, 0)
        self.store.prepare_room_delivery_parts_sync(claim.key, 2)
        self.assertFalse(self.store.acknowledge_room_delivery_part_sync(claim.key, 1, 502))
        self.assertTrue(self.store.acknowledge_room_delivery_part_sync(claim.key, 0, 501))
        self.assertTrue(self.store.acknowledge_room_delivery_part_sync(claim.key, 1, 502))
        reopened = LocalStore(self.path)
        reopened.initialize_sync()
        reopened.recover_room_delivery_claims_sync()
        self.assertTrue(reopened.finish_mapped_room_delivery_sync(claim.key))
        self.assertEqual([r.destination_channel_id for r in reopened.list_room_deliveries_sync()], [30])

    def test_changed_scope_holds_acknowledged_claim_for_review(self):
        self.store.enqueue_room_deliveries_sync(1, 10, 100)
        claim = self.store.claim_room_delivery_sync(1, 20, 0)
        self.store.prepare_room_delivery_parts_sync(claim.key, 1)
        self.store.acknowledge_room_delivery_part_sync(claim.key, 0, 501)
        self.store.set_translation_room_channel_language_sync(1, 20, "es")
        self.assertFalse(self.store.finish_mapped_room_delivery_sync(claim.key))

    def test_uncertain_send_retires_without_retry_and_unblocks_destination(self):
        self.store.enqueue_room_deliveries_sync(1, 10, 100)
        self.store.enqueue_room_deliveries_sync(1, 10, 101)
        claim = self.store.claim_room_delivery_sync(1, 20, 0)
        self.store.prepare_room_delivery_parts_sync(claim.key, 2)
        self.store.acknowledge_room_delivery_part_sync(claim.key, 0, 501)
        self.store.mark_room_delivery_uncertain_sync(claim.key)
        self.assertEqual(self.store.reconcile_room_deliveries_sync(0), (0, 1))
        self.assertEqual(self.store.terminal_room_destinations_sync(claim.key[:3]), {20})
        self.assertEqual(self.store.get_bridge_origin_for_translated_sync(1, 501).origin_message_id, 100)
        self.assertEqual(self.store.claim_room_delivery_sync(1, 20, 0).origin_message_id, 101)
        self.assertEqual(self.store.reconcile_room_deliveries_sync(0), (0, 0))

    def test_unknown_zero_receipt_is_not_retried_after_restart_or_duplicate_event(self):
        self.store.enqueue_room_deliveries_sync(1, 10, 100)
        claim = self.store.claim_room_delivery_sync(1, 20, 0)
        self.store.prepare_room_delivery_parts_sync(claim.key, 1)
        self.store.mark_room_delivery_uncertain_sync(claim.key)
        reopened = LocalStore(self.path)
        reopened.initialize_sync()
        self.assertEqual(reopened.reconcile_room_deliveries_sync(0), (0, 1))
        self.assertEqual(reopened.enqueue_room_deliveries_sync(1, 10, 100), 0)
        self.assertIsNone(reopened.claim_room_delivery_sync(1, 20, 0))
        self.assertEqual(reopened.terminal_room_destinations_sync(claim.key[:3]), {20})

    def test_complete_uncertain_receipts_resolve_as_success(self):
        self.store.enqueue_room_deliveries_sync(1, 10, 100)
        claim = self.store.claim_room_delivery_sync(1, 20, 0)
        self.store.prepare_room_delivery_parts_sync(claim.key, 1)
        self.store.acknowledge_room_delivery_part_sync(claim.key, 0, 501)
        self.store.mark_room_delivery_uncertain_sync(claim.key)
        self.assertEqual(self.store.reconcile_room_deliveries_sync(0), (1, 0))
        self.assertEqual(self.store.terminal_room_destinations_sync(claim.key[:3]), set())

    def test_expired_pending_work_retires_but_active_claim_is_untouched(self):
        from translator_bot.db import ROOM_DELIVERY_MAX_AGE_SECONDS
        self.store.enqueue_room_deliveries_sync(1, 10, 100)
        claim = self.store.claim_room_delivery_sync(1, 20, 0)
        now = claim.queued_at + ROOM_DELIVERY_MAX_AGE_SECONDS
        self.assertEqual(self.store.reconcile_room_deliveries_sync(now - 1), (0, 0))
        self.assertEqual(self.store.reconcile_room_deliveries_sync(now), (0, 1))
        self.assertEqual([row.key for row in self.store.list_room_deliveries_sync()], [claim.key])
        self.assertEqual(self.store.terminal_room_destinations_sync(claim.key[:3]), {30})

    def test_changed_scope_does_not_resume_uncertain_receipts(self):
        self.store.enqueue_room_deliveries_sync(1, 10, 100)
        claim = self.store.claim_room_delivery_sync(1, 20, 0)
        self.store.prepare_room_delivery_parts_sync(claim.key, 1)
        self.store.acknowledge_room_delivery_part_sync(claim.key, 0, 501)
        self.store.mark_room_delivery_uncertain_sync(claim.key)
        self.store.set_translation_room_channel_language_sync(1, 20, "es")
        self.assertEqual(self.store.reconcile_room_deliveries_sync(0), (0, 1))
        self.assertEqual(self.store.terminal_room_destinations_sync(claim.key[:3]), {20})

    def test_restart_requeues_claim_that_never_reached_request_preparation(self):
        self.store.enqueue_room_deliveries_sync(1, 10, 100)
        claim = self.store.claim_room_delivery_sync(1, 20, 0)
        self.assertEqual(claim.expected_parts, 0)
        reopened = LocalStore(self.path)
        reopened.initialize_sync()
        self.assertEqual(reopened.recover_room_delivery_claims_sync(), 0)
        retry = reopened.claim_room_delivery_sync(1, 20, 0)
        self.assertEqual(retry.key, claim.key)
        self.assertEqual(retry.attempts, 2)

    def test_restart_does_not_retry_unsent_claim_for_deleted_original(self):
        self.store.enqueue_room_deliveries_sync(1, 10, 100)
        claim = self.store.claim_room_delivery_sync(1, 20, 0)
        self.store.mark_pending_room_deletion_sync(1, 10, 100, False)
        self.assertEqual(self.store.recover_room_delivery_claims_sync(), 1)
        self.assertIsNone(self.store.claim_room_delivery_sync(1, 20, 0))

    def test_concurrent_workers_claim_each_destination_only_once(self):
        from concurrent.futures import ThreadPoolExecutor

        self.store.enqueue_room_deliveries_sync(1, 10, 100)
        self.store.enqueue_room_deliveries_sync(1, 10, 101)
        destinations = [20, 30] * 6
        with ThreadPoolExecutor(max_workers=6) as pool:
            claims = list(pool.map(lambda channel: self.store.claim_room_delivery_sync(1, channel, 0), destinations))
        self.assertEqual(sorted((row.destination_channel_id, row.origin_message_id)
                                for row in claims if row is not None), [(20, 100), (30, 100)])

    def test_burst_drains_in_order_without_waiting_for_blocked_destination(self):
        from concurrent.futures import ThreadPoolExecutor

        originals = list(range(100, 140))
        with ThreadPoolExecutor(max_workers=4) as pool:
            counts = list(pool.map(lambda message_id: self.store.enqueue_room_deliveries_sync(1, 10, message_id),
                                   reversed(originals)))
        self.assertEqual(sum(counts), 80)
        blocked = self.store.claim_room_delivery_sync(1, 20, 0)
        self.store.prepare_room_delivery_parts_sync(blocked.key, 1)
        self.store.mark_room_delivery_uncertain_sync(blocked.key)
        for message_id in originals:
            delivery = self.store.claim_room_delivery_sync(1, 30, 0)
            self.assertEqual(delivery.origin_message_id, message_id)
            self.assertTrue(self.store.prepare_room_delivery_parts_sync(delivery.key, 1))
            self.assertTrue(self.store.acknowledge_room_delivery_part_sync(delivery.key, 0, 1000 + message_id))
            self.assertTrue(self.store.finish_mapped_room_delivery_sync(delivery.key))
        self.assertIsNone(self.store.claim_room_delivery_sync(1, 30, 0))
        self.assertIsNone(self.store.claim_room_delivery_sync(1, 20, 0))
        self.assertEqual(self.store.reconcile_room_deliveries_sync(0), (0, 1))
        self.assertEqual(self.store.claim_room_delivery_sync(1, 20, 0).origin_message_id, 101)
