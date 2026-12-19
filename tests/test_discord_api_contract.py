"""Contract checks against the installed production Discord SDK, without a token."""
import inspect
import io
import unittest

import discord


class DiscordApiContractTests(unittest.TestCase):
    def test_production_sdk_is_installed(self):
        self.assertEqual(discord.__version__, "2.7.1")

    def test_webhook_native_delivery_parameters(self):
        params = inspect.signature(discord.Webhook.send).parameters
        self.assertTrue({"content", "username", "avatar_url", "files", "wait", "allowed_mentions", "silent", "suppress_embeds"} <= params.keys())

    def test_webhook_edit_preserves_media_and_identity(self):
        params = inspect.signature(discord.Webhook.edit_message).parameters
        self.assertTrue({"message_id", "content", "attachments", "allowed_mentions"} <= params.keys())
        self.assertIn("suppress", inspect.signature(discord.Message.edit).parameters)
        self.assertEqual(discord.AllowedMentions.none().to_dict()["parse"], [])

    def test_file_upload_supports_spoilers(self):
        with io.BytesIO(b"example") as stream:
            file = discord.File(stream, filename="image.png", spoiler=True, description="A sunset")
            try:
                self.assertTrue(file.spoiler)
                self.assertEqual(file.description, "A sunset")
                self.assertEqual(file.filename, "SPOILER_image.png")
            finally:
                file.close()

    def test_required_channel_permissions_exist(self):
        perms = discord.Permissions(
            view_channel=True, send_messages=True, read_message_history=True, add_reactions=True,
            embed_links=True, attach_files=True, manage_webhooks=True, manage_messages=True,
        )
        self.assertTrue(perms.manage_messages and perms.manage_webhooks)
        self.assertFalse(perms.administrator)
