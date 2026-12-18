from contextlib import closing
import sqlite3
import tempfile
import unittest
from pathlib import Path

from translator_bot.db import GuildSettings, LocalStore


class DeveloperControlStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "bot.sqlite3"
        self.store = LocalStore(self.path)
        self.store.initialize_sync()

    def tearDown(self):
        self.tmp.cleanup()

    def test_suspend_restore_and_audit_survive_restart(self):
        self.store.upsert_guild_sync(GuildSettings(123, True, "ko", True))
        self.store.set_developer_control_sync(123, "paused", 999, "moderation")
        restarted = LocalStore(self.path)
        restarted.initialize_sync()
        self.assertEqual(restarted.list_developer_controls_sync(), {123: "paused"})
        self.assertTrue(restarted.get_guild_sync(123).enabled)
        self.assertEqual(restarted.get_guild_sync(123).default_target, "ko")
        restarted.set_developer_control_sync(123, "active", 999)
        self.assertEqual(restarted.list_developer_controls_sync(), {})
        self.assertEqual([row["action"] for row in restarted.list_developer_audit_sync(123)], ["active", "paused"])

    def test_ban_is_independent_of_server_membership_and_can_be_lifted(self):
        self.store.set_developer_control_sync(567, "banned", 999)
        self.assertEqual(LocalStore(self.path).list_developer_controls_sync(), {567: "banned"})
        self.store.set_developer_control_sync(567, "active", 999)
        self.assertNotIn(567, LocalStore(self.path).list_developer_controls_sync())

    def test_invalid_access_state_cannot_be_persisted(self):
        with self.assertRaises(ValueError):
            self.store.set_developer_control_sync(123, "superuser", 999)
        self.assertEqual(self.store.list_developer_controls_sync(), {})

    def test_developer_actions_do_not_modify_room_or_usage_data(self):
        self.store.link_translation_channel_sync(123, 10, 20, "es", 999)
        self.store.record_usage_sync(123, 1, 50, 0)
        self.store.set_developer_control_sync(123, "banned", 999)
        self.store.record_developer_action_sync(123, 999, "leave")
        self.assertIsNotNone(self.store.get_translation_room_for_channel_sync(123, 10))
        self.assertEqual(self.store.get_usage_sync(123)["characters"], 50)
        self.assertEqual([r["action"] for r in self.store.list_developer_audit_sync(123)], ["leave", "banned"])

    def test_repeated_initialize_keeps_existing_database(self):
        self.store.set_developer_control_sync(123, "banned", 999)
        self.store.initialize_sync()
        self.assertEqual(self.store.list_developer_controls_sync(), {123: "banned"})
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM developer_audit").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
