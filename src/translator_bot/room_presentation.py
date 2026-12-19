from __future__ import annotations

import re
from dataclasses import dataclass

from .text_utils import chunk_text

_LEGACY_PROFILE = re.compile(r"^↗ \[Profile\]\(https://discord\.com/users/\d+\)\n?")
_REPLY_HEADER = re.compile(
    r"^↪ (?:\[.+\]\(https://discord\.com/channels/\d+/\d+/\d+\)|\*\*.+\*\*)\n> [^\n]*\n\n",
)
_MARKDOWN_SPECIAL = re.compile(r"([\\\[\]()*_`~|>])")
_PROFILE_URL = re.compile(r"https://discord\.com/users/\d+")
_MEDIA_FILE = re.compile(r"\.(?:png|jpe?g|gif|webp|avif|mp4|webm|mov)$", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class ReplyPreview:
    author_name: str
    url: str | None
    excerpt: str


def profile_link(user_id: int) -> str:
    return f"https://discord.com/users/{user_id}"


def reply_header(reply: ReplyPreview) -> str:
    name = _MARKDOWN_SPECIAL.sub(r"\\\1", reply.author_name[:80].replace("\n", " "))
    excerpt = " ".join(reply.excerpt.split())[:180]
    label = f"[{name}]({reply.url})" if reply.url else f"**{name}**"
    return f"↪ {label}\n> {excerpt}\n\n"


def room_description(content: str, reply: ReplyPreview | None = None) -> str:
    """Plain webhook text, with a compact reply context only when applicable."""
    return f"{reply_header(reply)}{content}" if reply is not None else content


def room_chunks(content: str, reply: ReplyPreview | None, limit: int) -> list[str]:
    if reply is None:
        return chunk_text(content, limit)
    header = reply_header(reply)
    chunks = chunk_text(content, limit - len(header))
    return [header + chunks[0], *chunks[1:]]


def room_body(content: str) -> str:
    return _REPLY_HEADER.sub("", _LEGACY_PROFILE.sub("", content or "", count=1), count=1)


def reply_excerpt(content: str, *, limit: int = 180) -> str:
    clean = " ".join(room_body(content).split())
    if not clean:
        return "Attachment or sticker"
    return clean if len(clean) <= limit else clean[: limit - 1].rstrip() + "…"


def attachment_fallback(filename: str, url: str, *, spoiler: bool = False) -> str:
    """A bare media URL lets Discord generate its regular image/video preview."""
    if _MEDIA_FILE.search(filename) and not spoiler:
        return url
    name = _MARKDOWN_SPECIAL.sub(r"\\\1", filename.replace("\n", " "))
    if spoiler:
        return f"||📎 [{name}](<{url}>)||"
    return f"📎 [{name}]({url})"


def room_message_text(message) -> str:
    text = getattr(message, "content", "") or ""
    if getattr(message, "webhook_id", None) is None:
        return text
    if text:
        return room_body(text)
    # Messages posted by v1.7.3/v1.8.0 used embeds for all translated text.
    for embed in getattr(message, "embeds", ()):
        author = getattr(embed, "author", None)
        if _PROFILE_URL.fullmatch(getattr(author, "url", "") or ""):
            return room_body(getattr(embed, "description", "") or "")
    return text


def room_author_name(message) -> str:
    for embed in getattr(message, "embeds", ()) if getattr(message, "webhook_id", None) else ():
        author = getattr(embed, "author", None)
        if _PROFILE_URL.fullmatch(getattr(author, "url", "") or ""):
            return getattr(author, "name", None) or message.author.display_name
    return message.author.display_name
