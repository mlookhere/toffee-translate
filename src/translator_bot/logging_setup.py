from __future__ import annotations

import atexit
import logging
import queue
from logging.handlers import QueueHandler, QueueListener, RotatingFileHandler
from pathlib import Path

_listener: QueueListener | None = None


def _stop_listener() -> None:
    global _listener
    listener = _listener
    _listener = None
    if listener is not None:
        try:
            listener.stop()
        except Exception:
            pass


def configure_logging(log_dir: Path, level: str) -> None:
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
    queue_handler = QueueHandler(log_queue)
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
