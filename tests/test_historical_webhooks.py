"""Historical webhook ownership recovery, using the installed SDK module."""
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

from translator_bot.bridge import BridgeWebhookManager


class HistoricalWebhookTests(IsolatedAsyncioTestCase):
    async def test_exact_owned_webhook_is_selected(self):
        manager = BridgeWebhookManager(SimpleNamespace(user=SimpleNamespace(id=1)))
        old = SimpleNamespace(id=10, user=SimpleNamespace(id=1), token="test-token")
        other = SimpleNamespace(id=20, user=SimpleNamespace(id=1), token="test-token")
        channel = SimpleNamespace(webhooks=AsyncMock(return_value=[other, old]))
        self.assertIs(await manager.find_owned(channel, 10), old)
        self.assertIsNone(await manager.find_owned(channel, 30))

    async def test_foreign_or_non_executable_webhook_cannot_be_used(self):
        manager = BridgeWebhookManager(SimpleNamespace(user=SimpleNamespace(id=1)))
        for webhook in (
            SimpleNamespace(id=10, user=SimpleNamespace(id=2), token="test-token"),
            SimpleNamespace(id=10, user=SimpleNamespace(id=1), token=None),
        ):
            with self.subTest(webhook=webhook):
                channel = SimpleNamespace(webhooks=AsyncMock(return_value=[webhook]))
                with self.assertRaises(RuntimeError):
                    await manager.find_owned(channel, 10)
