import logging
import queue
import unittest
from urllib.parse import quote
from unittest.mock import patch

from translator_bot.config import Settings
from translator_bot.db import BridgeWebhook
from translator_bot.logging_setup import PrivacyQueueHandler


class PrivacyLoggingTests(unittest.TestCase):
    def setUp(self):
        self.secret = "test-key+/="
        self.log_queue = queue.SimpleQueue()
        self.handler = PrivacyQueueHandler(self.log_queue, (self.secret, ""))

    def test_credentials_redacted_before_queueing(self):
        record = logging.LogRecord("test", logging.WARNING, __file__, 10,
            "key=%s encoded=%s https://discord.com/api/webhooks/123/webhook-example?wait=true "
            "https://provider.invalid/api?key=other-example&model=nmt Authorization: Bearer sample-bearer",
            (self.secret, quote(self.secret, safe="")), None)
        self.handler.handle(record)
        queued = self.log_queue.get_nowait()
        for value in (self.secret, quote(self.secret, safe=""), "webhook-example", "other-example", "sample-bearer"):
            self.assertNotIn(value, queued.msg)
        self.assertIn("model=nmt", queued.msg)
        self.assertIn("[redacted]", queued.msg)
        self.assertIn(self.secret, record.getMessage())

    def test_exception_payloads_and_chained_errors_not_queued(self):
        try:
            try:
                raise ValueError("private conversation contents")
            except ValueError as cause:
                raise RuntimeError("raw provider response") from cause
        except RuntimeError as error:
            record = logging.LogRecord("test", logging.ERROR, __file__, 10,
                "Request failed: %s", (error,), (type(error), error, error.__traceback__))
            self.handler.handle(record)
        queued = self.log_queue.get_nowait()
        self.assertNotIn("private conversation contents", queued.msg)
        self.assertNotIn("raw provider response", queued.msg)
        self.assertIn("RuntimeError", queued.msg)
        self.assertIn("test_privacy_logging.py", queued.msg)
        self.assertIsNone(queued.exc_info)

    def test_mapping_args_and_error_status_remain_useful(self):
        class ProviderFailure(Exception):
            status = 429
            code = 10004
        record = logging.LogRecord("test", logging.WARNING, __file__, 10,
            "%(failure)s", ({"failure": ProviderFailure("private message")},), None)
        self.handler.handle(record)
        self.assertEqual(self.log_queue.get_nowait().msg, "ProviderFailure HTTP 429 code 10004")

    def test_secret_fields_are_excluded_from_repr(self):
        with patch.dict("os.environ", {"DISCORD_TOKEN": "secret-discord",
                "GOOGLE_TRANSLATE_API_KEY": "secret-google", "DEEPL_API_KEY": "secret-deepl",
                "GEMINI_API_KEY": "secret-gemini"}):
            settings = Settings.load()
        for value in ("secret-discord", "secret-google", "secret-deepl", "secret-gemini"):
            self.assertNotIn(value, repr(settings))
        self.assertNotIn("secret-webhook", repr(BridgeWebhook(1, 2, 3, "secret-webhook")))
