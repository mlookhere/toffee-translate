from __future__ import annotations

import asyncio
import logging
import re
import urllib.request
from dataclasses import dataclass

import discord

log = logging.getLogger(__name__)

CUSTOM_EMOJI_RE = re.compile(r"<(a?):([A-Za-z0-9_]{1,64}):(\d{5,24})>")
APP_EMOJI_PREFIX = "tt"
APP_EMOJI_SOFT_LIMIT = 1990
MAX_EMOJI_BYTES = 256 * 1024


@dataclass(frozen=True, slots=True)
class CustomEmojiRef:
    animated: bool
    name: str
    emoji_id: int

    @property
    def token(self) -> str:
        return f"<{'a' if self.animated else ''}:{self.name}:{self.emoji_id}>"


class ApplicationEmojiBridge:
    """Mirror external custom emoji into application-owned emoji.

    Users with Nitro can post emoji from servers the bot may not belong to. Reusing
    the original ``<:name:id>`` token from a webhook can therefore render as plain
    text. Discord applications can own up to 2000 app emoji, and app emoji do not
    require USE_EXTERNAL_EMOJIS. We clone an emoji once, cache it under a stable name
    derived from the source snowflake, then replace the outgoing token globally.
    """

    def __init__(self, bot, *, enabled: bool = True):
        self.bot = bot
        self.enabled = enabled
        self._load_lock = asyncio.Lock()
        self._create_lock = asyncio.Lock()
        self._loaded = False
        self._source_to_markup: dict[int, str] = {}
        self._application_ids: set[int] = set()
        self._application_count = 0

    @property
    def mapped_count(self) -> int:
        return len(self._source_to_markup)

    @property
    def application_count(self) -> int:
        return self._application_count

    @staticmethod
    def refs(text: str) -> list[CustomEmojiRef]:
        found: list[CustomEmojiRef] = []
        seen: set[int] = set()
        for match in CUSTOM_EMOJI_RE.finditer(text or ""):
            emoji_id = int(match.group(3))
            if emoji_id in seen:
                continue
            seen.add(emoji_id)
            found.append(CustomEmojiRef(bool(match.group(1)), match.group(2), emoji_id))
        return found

    async def _load_existing(self) -> None:
        if self._loaded or not self.enabled:
            return
        async with self._load_lock:
            if self._loaded:
                return
            try:
                emojis = await self.bot.fetch_application_emojis()
            except (discord.HTTPException, discord.MissingApplicationID) as exc:
                log.warning("Could not load application emoji cache: %s", exc)
                self._loaded = True
                return
            self._application_count = len(emojis)
            for emoji in emojis:
                self._application_ids.add(int(emoji.id))
                name = str(getattr(emoji, "name", "") or "")
                if name.startswith(APP_EMOJI_PREFIX) and name[len(APP_EMOJI_PREFIX):].isdigit():
                    source_id = int(name[len(APP_EMOJI_PREFIX):])
                    animated = bool(getattr(emoji, "animated", False))
                    self._source_to_markup[source_id] = (
                        f"<{'a' if animated else ''}:{name}:{emoji.id}>"
                    )
            self._loaded = True
            log.info(
                "Loaded %d application emoji (%d translation-bridge mappings)",
                self._application_count,
                len(self._source_to_markup),
            )

    @staticmethod
    def _download(ref: CustomEmojiRef) -> bytes:
        ext = "gif" if ref.animated else "png"
        url = f"https://cdn.discordapp.com/emojis/{ref.emoji_id}.{ext}?size=128&quality=lossless"
        req = urllib.request.Request(url, headers={"User-Agent": "ToffeeTranslate/1.5"})
        with urllib.request.urlopen(req, timeout=12) as response:
            data = response.read(MAX_EMOJI_BYTES + 1)
        if not data:
            raise RuntimeError("empty emoji asset")
        if len(data) > MAX_EMOJI_BYTES:
            raise RuntimeError(f"emoji asset exceeds Discord's {MAX_EMOJI_BYTES // 1024} KiB app-emoji limit")
        return data

    async def _ensure(self, ref: CustomEmojiRef) -> str | None:
        await self._load_existing()
        if ref.emoji_id in self._application_ids:
            # The source token already references one of our application emoji.
            return ref.token
        cached = self._source_to_markup.get(ref.emoji_id)
        if cached:
            return cached

        async with self._create_lock:
            cached = self._source_to_markup.get(ref.emoji_id)
            if cached:
                return cached
            if self._application_count >= APP_EMOJI_SOFT_LIMIT:
                log.warning(
                    "Application emoji bridge is near Discord's 2000 emoji limit; "
                    "leaving external emoji %s unchanged",
                    ref.emoji_id,
                )
                return None
            try:
                image = await asyncio.to_thread(self._download, ref)
                name = f"{APP_EMOJI_PREFIX}{ref.emoji_id}"
                emoji = await self.bot.create_application_emoji(name=name, image=image)
            except (discord.HTTPException, discord.MissingApplicationID, OSError, RuntimeError) as exc:
                log.warning("Could not mirror custom emoji %s (%s): %s", ref.emoji_id, ref.name, exc)
                return None

            animated = bool(getattr(emoji, "animated", ref.animated))
            markup = f"<{'a' if animated else ''}:{emoji.name}:{emoji.id}>"
            self._source_to_markup[ref.emoji_id] = markup
            self._application_ids.add(int(emoji.id))
            self._application_count += 1
            log.info("Mirrored external emoji %s (%s) as application emoji %s", ref.emoji_id, ref.name, emoji.id)
            return markup


    @staticmethod
    def _custom_parts(emoji) -> tuple[int | None, str, bool]:
        emoji_id = getattr(emoji, "id", None)
        name = getattr(emoji, "name", None)
        animated = bool(getattr(emoji, "animated", False))
        if emoji_id is None and isinstance(emoji, str):
            match = CUSTOM_EMOJI_RE.fullmatch(emoji)
            if match:
                return int(match.group(3)), match.group(2), bool(match.group(1))
            return None, emoji, False
        return (int(emoji_id) if emoji_id is not None else None), str(name or emoji), animated

    def reaction_key(self, emoji) -> str:
        """Stable identity shared by an external emoji and its app-owned clone."""
        emoji_id, name, _ = self._custom_parts(emoji)
        if emoji_id is None:
            return f"u:{name}"
        if name.startswith(APP_EMOJI_PREFIX) and name[len(APP_EMOJI_PREFIX):].isdigit():
            return f"c:{int(name[len(APP_EMOJI_PREFIX):])}"
        return f"c:{emoji_id}"

    async def reaction_token(self, emoji) -> str:
        """Return an emoji value suitable for Message.add_reaction.

        Custom reactions are normalized to application-owned emoji so Nitro emoji
        from guilds the bot cannot access can still be represented in every room.
        """
        emoji_id, name, animated = self._custom_parts(emoji)
        if emoji_id is None:
            return name
        if name.startswith(APP_EMOJI_PREFIX) and name[len(APP_EMOJI_PREFIX):].isdigit():
            return f"<{'a' if animated else ''}:{name}:{emoji_id}>"
        ref = CustomEmojiRef(animated=animated, name=name, emoji_id=emoji_id)
        mirrored = await self._ensure(ref) if self.enabled else None
        return mirrored or f"<{'a' if animated else ''}:{name}:{emoji_id}>"

    async def prepare(self) -> None:
        """Load existing application emoji into RAM before the first bridged message."""
        await self._load_existing()

    async def prewarm(self, text: str) -> None:
        """Create any missing app emoji while translation inference is running."""
        if not self.enabled:
            return
        refs = self.refs(text)
        if not refs:
            return
        # Creation routes are specially rate limited by Discord, so create serially.
        for ref in refs:
            await self._ensure(ref)

    async def rewrite(self, text: str) -> str:
        if not self.enabled or not text or not CUSTOM_EMOJI_RE.search(text):
            return text
        refs = {ref.emoji_id: ref for ref in self.refs(text)}
        replacements: dict[int, str] = {}
        for emoji_id, ref in refs.items():
            markup = await self._ensure(ref)
            if markup:
                replacements[emoji_id] = markup
        if not replacements:
            return text

        def repl(match: re.Match[str]) -> str:
            return replacements.get(int(match.group(3)), match.group(0))

        return CUSTOM_EMOJI_RE.sub(repl, text)
