from contextlib import closing
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from translator_bot.db import (
    BridgeWebhook,
    ChannelRule,
    GuildSettings,
    LocalStore,
    UserSettings,
    room_setup_snapshot,
)


class LocalStoreTests(unittest.TestCase):
    def test_roundtrip_and_multilingual_room(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = LocalStore(Path(tmp) / "state.sqlite3")
            store.initialize_sync()

            store.upsert_guild_sync(GuildSettings(1, True, "fr", False))
            self.assertEqual(store.get_guild_sync(1).default_target, "fr")

            store.upsert_user_sync(UserSettings(2, "de", True))
            self.assertTrue(store.get_user_sync(2).opt_out)

            rule = ChannelRule(1, 3, True, ("es", "fr"), None, False, "reply")
            store.upsert_channel_rule_sync(rule)
            self.assertEqual(store.get_channel_rule_sync(1, 3).target_languages, ("es", "fr"))

            room = store.link_translation_channel_sync(1, 10, 20, "ko", 99)
            self.assertEqual(room.primary_channel_id, 10)
            self.assertEqual(room.primary_language, "en")

            # Adding from an existing satellite joins the same room, rather than
            # creating a second one. This enables General <-> Korean <-> Spanish.
            room2 = store.link_translation_channel_sync(1, 20, 30, "es", 99)
            self.assertEqual(room2.room_id, room.room_id)
            with self.assertRaises(ValueError):
                store.link_translation_channel_sync(1, 20, 10, "ko", 99)
            members = store.list_translation_room_channels_sync(room.room_id)
            self.assertEqual(
                {(m.channel_id, m.language, m.is_primary) for m in members},
                {(10, "en", True), (20, "ko", False), (30, "es", False)},
            )

            store.upsert_bridge_webhook_sync(BridgeWebhook(1, 20, 444, "secret-token"))
            webhook = store.get_bridge_webhook_sync(1, 20)
            self.assertEqual(webhook.webhook_id, 444)
            self.assertEqual(webhook.webhook_token, "secret-token")

            store.replace_bridge_message_links_sync(1, 10, 555, 20, [777, 778])
            links = store.get_bridge_message_links_for_destination_sync(1, 10, 555, 20)
            self.assertEqual([link.translated_message_id for link in links], [777, 778])
            reverse = store.get_bridge_origin_for_translated_sync(1, 777)
            self.assertEqual((reverse.origin_channel_id, reverse.origin_message_id), (10, 555))

            store.record_usage_sync(1, 1, 123, 0)
            usage = store.get_usage_sync(1, 30)
            self.assertEqual(usage["translations"], 1)
            self.assertEqual(usage["characters"], 123)

    def test_legacy_one_way_mirrors_migrate_to_english_room(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite3"
            conn = sqlite3.connect(path)
            conn.executescript(
                """
                CREATE TABLE channel_mirrors (
                    guild_id INTEGER NOT NULL,
                    source_channel_id INTEGER NOT NULL,
                    destination_channel_id INTEGER NOT NULL,
                    target_language TEXT NOT NULL,
                    source_language TEXT,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    translate_bots INTEGER NOT NULL DEFAULT 0,
                    created_by INTEGER,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (guild_id, source_channel_id, destination_channel_id)
                );
                INSERT INTO channel_mirrors VALUES(1, 100, 200, 'ko', NULL, 1, 0, 99, 'now');
                INSERT INTO channel_mirrors VALUES(1, 100, 300, 'es', NULL, 1, 0, 99, 'now');
                """
            )
            conn.commit()
            conn.close()

            store = LocalStore(path)
            store.initialize_sync()
            room = store.get_translation_room_for_channel_sync(1, 100)
            self.assertIsNotNone(room)
            self.assertEqual(room.primary_channel_id, 100)
            members = store.list_translation_room_channels_sync(room.room_id)
            self.assertEqual({m.channel_id: m.language for m in members}, {100: "en", 200: "ko", 300: "es"})
            store.set_translation_room_channel_language_sync(1, 200, "ja")
            store.remove_translation_room_channel_sync(1, 300)
            store.set_developer_control_sync(1, "paused", 99)
            store.upsert_user_sync(UserSettings(99, "zh", True))
            reopened = LocalStore(path)
            reopened.initialize_sync()
            members = reopened.list_translation_room_channels_sync(room.room_id)
            self.assertEqual({m.channel_id: m.language for m in members}, {100: "en", 200: "ja"})
            self.assertEqual(reopened.list_developer_controls_sync(), {1: "paused"})
            self.assertEqual(reopened.get_user_sync(99).preferred_language, "zh")
            self.assertTrue(reopened.get_user_sync(99).opt_out)
            reopened.delete_translation_room_for_channel_sync(1, 100)
            reopened.initialize_sync()
            self.assertIsNone(reopened.get_translation_room_for_channel_sync(1, 100))

    def test_existing_room_schema_never_replays_legacy_links(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite3"
            store = LocalStore(path)
            store.initialize_sync()
            with closing(sqlite3.connect(path)) as conn, conn:
                # Simulate an already-upgraded database from before the marker.
                conn.execute("DROP TABLE schema_migrations")
                conn.execute("CREATE TABLE channel_mirrors (guild_id, source_channel_id, destination_channel_id, target_language, enabled, created_by)")
                conn.execute("INSERT INTO channel_mirrors VALUES(1, 100, 200, 'ko', 1, 99)")
            store.initialize_sync()
            self.assertIsNone(store.get_translation_room_for_channel_sync(1, 100))
            with closing(sqlite3.connect(path)) as conn:
                self.assertEqual(conn.execute("SELECT count(*) FROM channel_mirrors").fetchone()[0], 1)

    def test_failed_initial_migration_rolls_back_schema_and_can_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite3"
            with closing(sqlite3.connect(path)) as conn, conn:
                conn.execute("CREATE TABLE channel_mirrors (guild_id, source_channel_id, destination_channel_id, target_language, enabled, created_by)")
                conn.execute("INSERT INTO channel_mirrors VALUES(1, 100, 200, 'ko', 1, 99)")
            store = LocalStore(path)
            migrate = store._migrate_legacy_channel_mirrors

            def interrupted(conn):
                migrate(conn)
                raise RuntimeError("interrupted migration")

            with patch.object(store, "_migrate_legacy_channel_mirrors", side_effect=interrupted):
                with self.assertRaisesRegex(RuntimeError, "interrupted"):
                    store.initialize_sync()
            with closing(sqlite3.connect(path)) as conn:
                self.assertIsNone(conn.execute("SELECT 1 FROM sqlite_master WHERE name='translation_rooms'").fetchone())
            store.initialize_sync()
            self.assertIsNotNone(store.get_translation_room_for_channel_sync(1, 200))

    def test_pending_room_deletion_survives_restart_until_atomic_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite3"
            store = LocalStore(path)
            store.initialize_sync()
            store.replace_bridge_message_links_sync(1, 10, 100, 20, [501])
            store.mark_pending_room_deletion_sync(1, 10, 100, True)
            store.mark_pending_room_deletion_sync(1, 10, 100, False)
            reopened = LocalStore(path)
            reopened.initialize_sync()
            self.assertEqual(reopened.list_pending_room_deletions_sync(), [(1, 10, 100, True)])
            self.assertTrue(reopened.has_pending_room_deletion_sync(1, 10, 100))
            self.assertIsNotNone(reopened.get_bridge_origin_for_translated_sync(1, 501))
            reopened.finish_pending_room_deletion_sync(1, 10, 100)
            self.assertFalse(reopened.has_pending_room_deletion_sync(1, 10, 100))
            self.assertEqual(reopened.get_bridge_message_links_sync(1, 10, 100), [])

    def test_pending_edits_survive_restart_and_deletion_supersedes_edit(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite3"
            store = LocalStore(path)
            store.initialize_sync()
            store.link_translation_channel_sync(1, 10, 20, "ko", 99)
            self.assertTrue(store.mark_pending_room_edit_sync(1, 10, 100))
            self.assertTrue(store.mark_pending_room_edit_sync(1, 10, 100))
            reopened = LocalStore(path)
            reopened.initialize_sync()
            self.assertEqual(reopened.list_pending_room_edits_sync(), [(1, 10, 100)])
            reopened.mark_pending_room_deletion_sync(1, 10, 100, True)
            self.assertFalse(reopened.has_pending_room_edit_sync(1, 10, 100))
            self.assertFalse(reopened.mark_pending_room_edit_sync(1, 10, 100))
            self.assertTrue(reopened.mark_pending_room_edit_sync(1, 10, 101))
            reopened.finish_pending_room_edit_sync(1, 10, 101)
            self.assertEqual(reopened.list_pending_room_edits_sync(), [])

    def test_live_route_rejects_unlinked_reassigned_or_changed_language(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = LocalStore(Path(tmp) / "state.sqlite3")
            store.initialize_sync()
            room = store.link_translation_channel_sync(1, 10, 20, "ko", 99)
            self.assertTrue(store.room_route_active_sync(1, 10, 20, room.room_id, "ko"))
            self.assertFalse(store.room_route_active_sync(1, 10, 10, room.room_id, "en"))
            self.assertFalse(store.room_route_active_sync(2, 10, 20, room.room_id, "ko"))
            store.set_translation_room_channel_language_sync(1, 20, "es")
            self.assertFalse(store.room_route_active_sync(1, 10, 20, room.room_id, "ko"))
            self.assertTrue(store.room_route_active_sync(1, 10, 20, room.room_id, "es"))
            store.remove_translation_room_channel_sync(1, 20)
            other = store.link_translation_channel_sync(1, 30, 20, "es", 99)
            self.assertFalse(store.room_route_active_sync(1, 10, 20, room.room_id, "es"))
            self.assertTrue(store.room_route_active_sync(1, 30, 20, other.room_id, "es"))

    def test_persisted_service_restrictions_block_live_route_across_store_instances(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite3"
            store = LocalStore(path)
            store.initialize_sync()
            room = store.link_translation_channel_sync(1, 10, 20, "ko", 99)
            other = store.link_translation_channel_sync(2, 30, 40, "ko", 99)
            route = (1, 10, 20, room.room_id, "ko")
            for status in ("paused", "banned"):
                LocalStore(path).set_developer_control_sync(1, status, 99)
                self.assertFalse(store.room_route_active_sync(*route))
                self.assertTrue(store.room_route_active_sync(2, 30, 40, other.room_id, "ko"))
            LocalStore(path).set_developer_control_sync(1, "active", 99)
            self.assertTrue(store.room_route_active_sync(*route))

    def test_pending_edit_scope_rejects_topology_changes_and_accepts_new_edit(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite3"
            store = LocalStore(path)
            store.initialize_sync()
            store.link_translation_channel_sync(1, 10, 20, "ko", 99)
            self.assertTrue(store.mark_pending_room_edit_sync(1, 10, 100))
            self.assertTrue(store.pending_room_edit_scope_matches_sync(1, 10, 100))
            store.link_translation_channel_sync(1, 10, 30, "es", 99)
            reopened = LocalStore(path)
            reopened.initialize_sync()
            self.assertFalse(reopened.pending_room_edit_scope_matches_sync(1, 10, 100))
            self.assertTrue(reopened.mark_pending_room_edit_sync(1, 10, 100))
            self.assertTrue(reopened.pending_room_edit_scope_matches_sync(1, 10, 100))
            reopened.set_translation_room_channel_language_sync(1, 20, "zh")
            self.assertFalse(reopened.pending_room_edit_scope_matches_sync(1, 10, 100))
            reopened.remove_translation_room_channel_sync(1, 20)
            self.assertFalse(reopened.mark_pending_room_edit_sync(1, 20, 101))

    def test_legacy_draft_edit_journal_without_scope_is_not_replayed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite3"
            conn = sqlite3.connect(path)
            try:
                conn.execute("CREATE TABLE pending_room_edits (guild_id INTEGER, origin_channel_id INTEGER, origin_message_id INTEGER, PRIMARY KEY(guild_id, origin_channel_id, origin_message_id))")
                conn.execute("INSERT INTO pending_room_edits VALUES (1,10,100)")
                conn.commit()
            finally:
                conn.close()
            store = LocalStore(path)
            store.initialize_sync()
            self.assertEqual(store.list_pending_room_edits_sync(), [(1, 10, 100)])
            self.assertFalse(store.pending_room_edit_scope_matches_sync(1, 10, 100))

    def test_setup_links_multiple_languages_atomically_and_preserves_primary(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = LocalStore(Path(tmp) / "state.sqlite3")
            store.initialize_sync()
            room = store.link_translation_channels_sync(1, 10, [(20, "en"), (30, "es")], 99, "ko")
            self.assertEqual(room.primary_language, "ko")
            self.assertEqual({m.channel_id: m.language for m in store.list_translation_room_channels_sync(room.room_id)},
                             {10: "ko", 20: "en", 30: "es"})
            self.assertEqual(store.link_translation_channel_sync(1, 20, 40, "zh", 99).primary_language, "ko")
            self.assertTrue(store.set_translation_room_channel_language_sync(1, 10, "ja"))
            self.assertEqual(store.get_translation_room_for_channel_sync(1, 40).primary_language, "ja")
            self.assertTrue(store.room_route_active_sync(1, 20, 10, room.room_id, "ja"))
            self.assertFalse(store.room_route_active_sync(1, 20, 10, room.room_id, "ko"))

    def test_setup_conflict_never_partially_links_or_changes_primary(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = LocalStore(Path(tmp) / "state.sqlite3")
            store.initialize_sync()
            room = store.link_translation_channel_sync(1, 10, 20, "ko", 99)
            other = store.link_translation_channel_sync(1, 30, 40, "es", 99)
            with self.assertRaises(ValueError):
                store.link_translation_channels_sync(1, 10, [(50, "fr"), (40, "ja")], 99, "zh")
            self.assertIsNone(store.get_translation_room_for_channel_sync(1, 50))
            self.assertEqual(store.get_translation_room_sync(room.room_id).primary_language, "en")
            self.assertEqual(store.get_translation_room_for_channel_sync(1, 40).room_id, other.room_id)
            with self.assertRaises(ValueError):
                store.link_translation_channels_sync(1, 10, [(20, "ko"), (20, "es")], 99)

    def test_repeat_setup_does_not_invalidate_existing_outbox_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = LocalStore(Path(tmp) / "state.sqlite3")
            store.initialize_sync()
            room = store.link_translation_channels_sync(1, 10, [(20, "ko"), (30, "es")], 99, "zh")
            store.enqueue_room_deliveries_sync(1, 10, 100)
            self.assertEqual(store.link_translation_channels_sync(
                1, 10, [(20, "ko"), (30, "es")], 99, "zh",
            ).room_id, room.room_id)
            claim = store.claim_room_delivery_sync(1, 20, 0)
            self.assertIsNotNone(claim)
            self.assertTrue(store.room_delivery_scope_active_sync(claim))
            self.assertEqual(store.set_translation_room_channel_language_sync(1, 10, "zh"), True)
            self.assertTrue(store.room_delivery_scope_active_sync(claim))

    def test_setup_snapshot_rejects_intervening_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite3"
            store = LocalStore(path)
            store.initialize_sync()
            other = LocalStore(path)
            empty = room_setup_snapshot(None, [])
            room = store.link_translation_channels_sync(
                1, 10, [(20, "ko")], 99, "en", expected_snapshot=empty,
            )
            def snapshot():
                current, members = store.list_translation_rooms_sync(1, include_disabled=True)[0]
                return room_setup_snapshot(current, members)

            with self.assertRaisesRegex(ValueError, "changed after preview"):
                store.link_translation_channels_sync(1, 10, [(30, "es")], 99, "zh", expected_snapshot=empty)
            for change in (
                lambda: other.set_translation_room_channel_language_sync(1, 20, "ja"),
                lambda: other.link_translation_channel_sync(1, 10, 40, "fr", 98),
                lambda: other.remove_translation_room_channel_sync(1, 40),
            ):
                before = snapshot()
                change()
                with self.assertRaisesRegex(ValueError, "changed after preview"):
                    store.link_translation_channels_sync(1, 10, [(30, "es")], 99, "zh", expected_snapshot=before)
                self.assertIsNone(store.get_translation_room_for_channel_sync(1, 30))
                self.assertEqual(store.get_translation_room_sync(room.room_id).primary_language, "en")
            self.assertEqual(store.link_translation_channels_sync(
                1, 10, [(30, "es")], 99, "zh", expected_snapshot=snapshot(),
            ).room_id, room.room_id)

    def test_setup_snapshot_includes_disabled_members_and_service_access(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite3"
            store = LocalStore(path)
            store.initialize_sync()
            room = store.link_translation_channel_sync(1, 10, 20, "ko", 99)
            before = room_setup_snapshot(room, store.list_translation_room_channels_sync(room.room_id))
            with closing(sqlite3.connect(path)) as conn, conn:
                conn.execute("UPDATE translation_room_channels SET enabled=0 WHERE channel_id=20")
            with self.assertRaisesRegex(ValueError, "changed after preview"):
                store.link_translation_channels_sync(1, 10, [(30, "es")], 99, "en", expected_snapshot=before)
            current, members = store.list_translation_rooms_sync(1, include_disabled=True)[0]
            self.assertEqual(len(members), 2)
            self.assertEqual(len(store.list_translation_rooms_sync(1)[0][1]), 1)
            store.set_developer_control_sync(1, "paused", 99)
            with self.assertRaisesRegex(ValueError, "unavailable"):
                store.link_translation_channels_sync(
                    1, 10, [(30, "es")], 99, "en", expected_snapshot=room_setup_snapshot(current, members),
                )
            self.assertIsNone(store.get_translation_room_for_channel_sync(1, 30))
 

    def test_self_service_role_persists_and_is_revocable(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite3"
            store = LocalStore(path)
            store.initialize_sync()
            store.link_translation_channels_sync(1, 10, [(20, "ko")], 99, "en",
                expected_snapshot=room_setup_snapshot(None, []), self_service_role=(20, 50), expected_access_revision=store.room_access_revision_sync(1))
            reopened = LocalStore(path)
            reopened.initialize_sync()
            self.assertEqual(reopened.list_room_language_roles_sync(1, 10), [(20, "ko", 50)])
            self.assertEqual(reopened.list_room_language_roles_sync(2, 10), [])
            self.assertEqual(reopened.list_room_language_roles_sync(1, 20), [])
            self.assertTrue(reopened.revoke_room_language_role_sync(1, 20))
            self.assertEqual(reopened.list_room_language_roles_sync(1, 10), [])

    def test_self_service_role_conflict_rolls_back_room_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = LocalStore(Path(tmp) / "state.sqlite3")
            store.initialize_sync()
            empty = room_setup_snapshot(None, [])
            store.link_translation_channels_sync(1, 10, [(20, "ko")], 99,
                expected_snapshot=empty, self_service_role=(20, 50), expected_access_revision=store.room_access_revision_sync(1))
            with self.assertRaisesRegex(ValueError, "another channel"):
                store.link_translation_channels_sync(1, 30, [(40, "es")], 99,
                    expected_snapshot=empty, self_service_role=(40, 50), expected_access_revision=store.room_access_revision_sync(1))
            self.assertIsNone(store.get_translation_room_for_channel_sync(1, 40))

    def test_self_service_role_invalidated_by_language_or_unlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = LocalStore(Path(tmp) / "state.sqlite3")
            store.initialize_sync()
            store.link_translation_channels_sync(1, 10, [(20, "ko")], 99,
                expected_snapshot=room_setup_snapshot(None, []), self_service_role=(20, 50), expected_access_revision=store.room_access_revision_sync(1))
            store.set_translation_room_channel_language_sync(1, 20, "es")
            store.set_translation_room_channel_language_sync(1, 20, "ko")
            self.assertEqual(store.list_room_language_roles_sync(1, 10), [])
            room, members = store.list_translation_rooms_sync(1)[0]
            store.link_translation_channels_sync(1, 10, [(20, "ko")], 99,
                expected_snapshot=room_setup_snapshot(room, members), self_service_role=(20, 50), expected_access_revision=store.room_access_revision_sync(1))
            store.remove_translation_room_channel_sync(1, 20)
            store.link_translation_channel_sync(1, 10, 20, "ko", 99)
            self.assertEqual(store.list_room_language_roles_sync(1, 10), [])

    def test_self_service_role_paused_and_unconfirmed_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = LocalStore(Path(tmp) / "state.sqlite3")
            store.initialize_sync()
            with self.assertRaisesRegex(ValueError, "confirmed destination"):
                store.link_translation_channels_sync(1, 10, [(20, "ko")], 99, self_service_role=(20, 50))
            store.link_translation_channels_sync(1, 10, [(20, "ko")], 99,
                expected_snapshot=room_setup_snapshot(None, []), self_service_role=(20, 50), expected_access_revision=store.room_access_revision_sync(1))
            store.set_developer_control_sync(1, "paused", 99)
            self.assertEqual(store.list_room_language_roles_sync(1, 10), [])

    def test_stale_role_preview_cannot_restore_revoked_access_even_after_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite3"
            store = LocalStore(path)
            store.initialize_sync()
            store.link_translation_channels_sync(1, 10, [(20, "ko")], 99,
                expected_snapshot=room_setup_snapshot(None, []), self_service_role=(20, 50),
                expected_access_revision=0)
            room, members = store.list_translation_rooms_sync(1)[0]
            snapshot = room_setup_snapshot(room, members)
            revision = store.room_access_revision_sync(1)
            self.assertTrue(store.revoke_room_language_role_sync(1, 20))
            store = LocalStore(path)
            store.initialize_sync()
            with self.assertRaisesRegex(ValueError, "Language access changed"):
                store.link_translation_channels_sync(1, 10, [(20, "ko"), (30, "es")], 99,
                    expected_snapshot=snapshot, self_service_role=(20, 50), expected_access_revision=revision)
            self.assertEqual(store.list_room_language_roles_sync(1, 10), [])
            self.assertIsNone(store.get_translation_room_for_channel_sync(1, 30))
            store.link_translation_channels_sync(1, 10, [(20, "ko")], 99,
                expected_snapshot=snapshot, self_service_role=(20, 50),
                expected_access_revision=store.room_access_revision_sync(1))
            self.assertEqual(store.list_room_language_roles_sync(1, 10), [(20, "ko", 50)])
            with self.assertRaisesRegex(ValueError, "Language access changed"):
                store.link_translation_channels_sync(1, 10, [(20, "ko")], 99,
                    expected_snapshot=snapshot, self_service_role=(20, 50), expected_access_revision=revision)

    def test_explicit_revocation_invalidates_pending_first_grant_only_in_same_guild(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = LocalStore(Path(tmp) / "state.sqlite3")
            store.initialize_sync()
            store.link_translation_channel_sync(1, 10, 20, "ko", 99)
            room, members = store.list_translation_rooms_sync(1)[0]
            snapshot = room_setup_snapshot(room, members)
            self.assertFalse(store.revoke_room_language_role_sync(1, 20))
            self.assertEqual(store.room_access_revision_sync(2), 0)
            with self.assertRaisesRegex(ValueError, "Language access changed"):
                store.link_translation_channels_sync(1, 10, [(20, "ko")], 99,
                    expected_snapshot=snapshot, self_service_role=(20, 50), expected_access_revision=0)


if __name__ == "__main__":
    unittest.main()
