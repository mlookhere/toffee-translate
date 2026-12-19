from __future__ import annotations

import re
from dataclasses import dataclass


PROTECTED_RE = re.compile(
    r"(```[\s\S]*?```|`[^`\n]+`|https?://\S+|<a?:\w+:\d+>|<@!?\d+>|<@&\d+>|<#\d+>|<t:\d+(?::[tTdDfFR])?>)",
    re.MULTILINE,
)


@dataclass(slots=True)
class ProtectedText:
    text: str
    replacements: dict[str, str]


def protect_discord_tokens(text: str) -> ProtectedText:
    replacements: dict[str, str] = {}

    def repl(match: re.Match[str]) -> str:
        token = f"ZXQPH{len(replacements):04d}QXZ"
        replacements[token] = match.group(0)
        return token

    return ProtectedText(PROTECTED_RE.sub(repl, text), replacements)


def restore_discord_tokens(text: str, replacements: dict[str, str]) -> str:
    result = text
    for token, original in replacements.items():
        # Models occasionally insert spaces around placeholder text, so handle that too.
        result = result.replace(token, original)
        spaced = " ".join(token)
        result = result.replace(spaced, original)
    return result



def protected_tokens_intact(text: str, replacements: dict[str, str]) -> bool:
    """Return True only when every protected Discord placeholder survived MT.

    Providers occasionally paraphrase or drop opaque placeholder strings.  A
    translated message must never silently lose a mention, URL, timestamp, code
    block, or custom emoji token, so the adaptive pipeline treats that provider
    result as invalid and lets another engine win the race.
    """
    for token in replacements:
        if token in text:
            continue
        # Some generative models insert spaces between placeholder characters.
        if " ".join(token) in text:
            continue
        return False
    return True


def restore_discord_tokens_strict(text: str, replacements: dict[str, str]) -> str | None:
    """Restore protected Discord tokens, or return None if any were lost."""
    if not protected_tokens_intact(text, replacements):
        return None
    return restore_discord_tokens(text, replacements)

def is_translatable_message(text: str, min_chars: int = 2) -> bool:
    stripped = text.strip()
    if len(stripped) < min_chars:
        return False
    if stripped.startswith(("/", "!", ".")) and len(stripped.split()) <= 2:
        return False
    without_tokens = PROTECTED_RE.sub("", stripped)
    return any(ch.isalpha() for ch in without_tokens)


def chunk_text(text: str, limit: int = 3900) -> list[str]:
    if len(text) <= limit:
        return [text]

    chunks: list[str] = []
    remaining = text
    while len(remaining) > limit:
        window = remaining[:limit + 1]
        cut = max(window.rfind("\n\n"), window.rfind("\n"), window.rfind(". "), window.rfind(" "))
        if cut < int(limit * 0.55):
            cut = limit
        else:
            cut += 1
        # Do not cut a Discord URL, mention, emoji, timestamp or code span in
        # half when that complete token can fit in the next message.
        for match in PROTECTED_RE.finditer(remaining):
            if match.start() >= cut:
                break
            if match.start() < cut < match.end() and match.end() - match.start() <= limit:
                cut = match.start() or match.end()
                break
        chunks.append(remaining[:cut].rstrip())
        remaining = remaining[cut:].lstrip()
    if remaining:
        chunks.append(remaining)
    return chunks


def sanitize_for_embed(text: str) -> str:
    # Avoid accidental mass mentions in translated output.
    return text.replace("@everyone", "@\u200beveryone").replace("@here", "@\u200bhere")
