from __future__ import annotations

from pathlib import Path
import unittest


class ContextMenuRegistrationTests(unittest.TestCase):
    def test_message_context_menu_is_named_translate(self):
        root = Path(__file__).resolve().parents[1]
        text = (root / "src" / "translator_bot" / "cogs" / "translation.py").read_text(encoding="utf-8")
        self.assertIn('app_commands.ContextMenu(', text)
        self.assertIn('name="Translate"', text)
        self.assertIn('callback=self.translate_message_context', text)


    def test_original_profile_context_menu_registration_and_cleanup(self):
        root = Path(__file__).resolve().parents[1]
        text = (root / "src" / "translator_bot" / "cogs" / "translation.py").read_text(encoding="utf-8")
        self.assertIn('name="View Original Profile"', text)
        self.assertIn('callback=self.view_original_profile', text)
        self.assertIn('self.bot.tree.add_command(self.profile_context)', text)
        self.assertIn('self.bot.tree.remove_command(self.profile_context.name', text)

    def test_admin_translation_room_context_menu_is_registered(self):
        root = Path(__file__).resolve().parents[1]
        text = (root / "src" / "translator_bot" / "cogs" / "admin.py").read_text(encoding="utf-8")
        self.assertIn('name="Auto-Translate Channel"', text)
        self.assertIn('callback=mirror_context_callback', text)
        self.assertIn('app_commands.default_permissions(manage_guild=True)', text)
        self.assertIn('MirrorLanguagePickerView', text)
        self.assertIn('MirrorTargetSelect', text)
        self.assertIn('MirrorLanguageRangeView', text)
        self.assertIn('MirrorDestinationView', text)
        self.assertIn('link_translation_channel', text)

    def test_global_sync_happens_even_with_dev_guild(self):
        root = Path(__file__).resolve().parents[1]
        text = (root / "src" / "translator_bot" / "app.py").read_text(encoding="utf-8")
        global_sync = text.index("global_synced = await self.tree.sync()")
        dev_branch = text.index("if self.settings.dev_guild_id:")
        self.assertLess(global_sync, dev_branch)
        self.assertIn("self.tree.copy_global_to(guild=guild)", text)
        self.assertIn("guild_synced = await self.tree.sync(guild=guild)", text)


if __name__ == "__main__":
    unittest.main()
