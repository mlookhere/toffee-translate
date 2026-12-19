from __future__ import annotations

import atexit
import copy
import re
import traceback
from urllib.parse import quote, quote_plus
import logging
import queue
from logging.handlers import QueueHandler, QueueListener, RotatingFileHandler
from pathlib import Path

_listener: QueueListener | None = None

_WEBHOOK = re.compile(r"(/webhooks/\d+/)[^/\s?#\"']+", re.IGNORECASE)
_QUERY_SECRET = re.compile(r"([?&](?:key|api_key|token|access_token)=)[^&\s\"'<>]+", re.IGNORECASE)
_AUTH = re.compile(r"((?:Bot|Bearer|DeepL-Auth-Key)\s+)[A-Za-z0-9._~+:/=-]+", re.IGNORECASE)


class PrivacyQueueHandler(QueueHandler):
    """Keep provider payloads and credentials out of both logging sinks."""

    def __init__(self, log_queue, secrets=()):
        super().__init__(log_queue)
        self.secrets = sorted(
            {form for secret in secrets if secret for form in (secret, quote(secret, safe=""), quote_plus(secret))},
            key=len, reverse=True,
        )

    def redact(self, message: str) -> str:
        for secret in self.secrets:
            message = message.replace(secret, "[redacted]")
        for pattern in (_WEBHOOK, _QUERY_SECRET, _AUTH):
            message = pattern.sub(r"\1[redacted]", message)
        return message

    @staticmethod
    def safe_arg(value):
        if not isinstance(value, BaseException):
            return value
        status = getattr(value, "status", None)
        code = getattr(value, "code", None)
        return type(value).__name__ + (f" HTTP {status}" if isinstance(status, int) else "") + (
            f" code {code}" if isinstance(code, int) else ""
        )

    def prepare(self, record):
        record = copy.copy(record)
        if isinstance(record.msg, BaseException):
            record.msg = self.safe_arg(record.msg)
        if isinstance(record.args, dict):
            record.args = {key: self.safe_arg(value) for key, value in record.args.items()}
        elif record.args:
            record.args = tuple(self.safe_arg(value) for value in record.args)
        message = record.getMessage()
        if record.exc_info and record.exc_info[1] is not None:
            error = record.exc_info[1]
            frames = traceback.extract_tb(record.exc_info[2])
            # Preserve locations without exception messages, source lines, or locals.
            locations = " -> ".join(f"{Path(frame.filename).name}:{frame.lineno}:{frame.name}" for frame in frames)
            message += f" | {self.safe_arg(error)} at {locations}"
        record.msg = self.redact(message)
        record.args = None
        record.exc_info = None
        record.exc_text = None
        record.stack_info = None
        return super().prepare(record)


def _stop_listener() -> None:
    global _listener
    listener = _listener
    _listener = None
    if listener is not None:
        try:
            listener.stop()
        except Exception:
            pass


def configure_logging(log_dir: Path, level: str, *, secrets: tuple[str, ...] = ()) -> None:
    """Configure non-blocking application logging.

    Discord's gateway heartbeat runs on the asyncio event-loop thread. Direct
    console/file handlers can block that thread on Windows when another worker is
    holding a logging handler lock or the filesystem stalls. QueueHandler keeps the
    event loop to a fast in-memory enqueue; a dedicated QueueListener performs the
    actual console and rotating-file I/O.
    """
    global _listener
    _stop_listener()

    log_dir.mkdir(parents=True, exist_ok=True)
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    console = logging.StreamHandler()
    console.setLevel(numeric_level)
    console.setFormatter(formatter)

    file_handler = RotatingFileHandler(
        log_dir / "translator-bot.log",
        maxBytes=5_000_000,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setLevel(numeric_level)
    file_handler.setFormatter(formatter)

    log_queue: queue.SimpleQueue = queue.SimpleQueue()
    queue_handler = PrivacyQueueHandler(log_queue, secrets)
    queue_handler.setLevel(numeric_level)

    root = logging.getLogger()
    root.setLevel(numeric_level)
    root.handlers.clear()
    root.addHandler(queue_handler)

    _listener = QueueListener(log_queue, console, file_handler, respect_handler_level=True)
    _listener.start()

    logging.getLogger("discord.http").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("stanza").setLevel(logging.ERROR)


atexit.register(_stop_listener)
