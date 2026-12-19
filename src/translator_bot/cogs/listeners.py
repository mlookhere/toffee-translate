from __future__ import annotations

import asyncio
import io
import logging
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from weakref import WeakValueDictionary

import discord
from discord.ext import commands

from ..cache import TTLCache
from ..db import RoomDelivery, TranslationRoom, TranslationRoomChannel
from ..discord_utils import translation_embeds
from ..languages import FLAG_TO_LANGUAGE
from ..room_presentation import (
    ReplyPreview, attachment_fallback, reply_excerpt, room_author_name,
    room_body, room_chunks, room_description, room_message_text,
)
from ..room_language import (
    RoomSourceResolution,
    confidence_guess_is_reliable,
    is_ambiguous_chat_noise,
    strong_script_language,
)
from ..text_utils import chunk_text, is_translatable_message
from ..translator import LanguageDetectionError, TranslationError

log = logging.getLogger(__name__)

BRIDGE_CONTENT_LIMIT = 1950


@dataclass(slots=True)
class PreparedAttachment:
    filename: str
    spoiler: bool
    url: str
    data: bytes | None
    description: str | None = None


class ListenerCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._reaction_seen: TTLCache[tuple[int, str], bool] = TTLCache(3000, 600)
        self._reaction_locks: WeakValueDictionary[tuple[int, int, str], asyncio.Lock] = WeakValueDictionary()
        self._tasks: set[asyncio.Task] = set()
        # Recent original human messages only. This is RAM-only conversational
        # context for the local Qwen translator; nothing here is written to SQLite.
        self._room_context: dict[int, deque[str]] = {}
        # Monotonic per-message generation guards prevent a background refinement
        # for an older edit from overwriting a newer mirrored copy.
        self._room_versions: dict[tuple[int, int, int], int] = {}
        self._room_deleted: TTLCache[tuple[int, int, int], bool] = TTLCache(50000, 3600)
        self._room_internal_deletes: TTLCache[tuple[int, int, int], bool] = TTLCache(50000, 600)
        self._room_locks: WeakValueDictionary[tuple[int, int, int], asyncio.Lock] = WeakValueDictionary()
        self._room_recovery_lock = asyncio.Lock()
        self._room_dispatch_wake = asyncio.Event()
        self._room_dispatch_task: asyncio.Task | None = None
        self._room_lifecycle_task: asyncio.Task | None = None
        self._room_dispatch_jobs: dict[tuple[int, int, int], asyncio.Task] = {}
        self._room_dispatch_inputs = TTLCache(512, 60)
        self._room_translation_cache = TTLCache(1024, 180)
        self._room_media_fallbacks = TTLCache(1024, 180)
        self._room_delivery_locks: WeakValueDictionary[tuple[int, int, int, int], asyncio.Lock] = WeakValueDictionary()

    def _room_group_lock(self, key: tuple[int, int, int]) -> asyncio.Lock:
        lock = self._room_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._room_locks[key] = lock
        return lock

    def _room_delivery_current(self, key: tuple[int, int, int], version: int | None) -> bool:
        return not self._room_deleted.get(key) and (
            version is None or self._room_versions.get(key) == version
        )

    def _spawn(self, coro) -> bool:
        if len(self._tasks) >= self.bot.settings.max_passive_jobs:
            coro.close()
            log.warning("Dropping translation job: queue limit %d reached", self.bot.settings.max_passive_jobs)
            return False
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return True

    async def cog_load(self) -> None:
        await self.bot.store.recover_room_delivery_claims()
        await self._reconcile_room_deliveries()
        self._room_dispatch_task = asyncio.create_task(self._room_dispatch_loop())
        self._room_lifecycle_task = asyncio.create_task(self._room_lifecycle_loop())

    def cog_unload(self) -> None:
        if self._room_dispatch_task is not None:
            self._room_dispatch_task.cancel()
        if self._room_lifecycle_task is not None:
            self._room_lifecycle_task.cancel()
        for task in (*self._tasks, *self._room_dispatch_jobs.values()):
            task.cancel()

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.guild is None or not self.bot.guild_access_allowed(message.guild.id):
            return
        if self.bot.user and message.author.id == self.bot.user.id:
            return

        # Messages delivered by translation-room webhooks must never be treated as
        # new room input. This is the hard guard against infinite A<->B loops.
        if message.webhook_id is not None:
            return

        guild_settings = await self.bot.store.get_guild(message.guild.id)
        if not guild_settings.enabled:
            return

        # A translation room is a human conversation bridge. Other bot messages
        # are intentionally not fanned out because they can create bot-to-bot loops.
        room = await self.bot.store.get_translation_room_for_channel(message.guild.id, message.channel.id)
        if room is not None:
            if not room.enabled or message.author.bot:
                return
            user_settings = await self.bot.store.get_user(message.author.id)
            if user_settings.opt_out:
                return
            has_payload = bool(message.content or message.attachments or message.stickers)
            if has_payload:
                if len(message.content or "") <= self.bot.settings.max_translation_chars:
                    key = (message.guild.id, message.channel.id, message.id)
                    async with self._room_group_lock(key):
                        if self._room_deleted.get(key):
                            return
                        # An edit event may precede completion of gateway intake.
                        # Durable enqueue, not the in-memory generation, deduplicates.
                        previously_seen = key in self._room_versions
                        if not await self.bot.store.enqueue_room_deliveries(*key):
                            return
                        if self._room_deleted.get(key):
                            await self.bot.store.cancel_pending_room_deliveries(key)
                            return
                        self._room_versions.setdefault(key, 1)
                    history = self._room_context.setdefault(
                        room.room_id,
                        deque(maxlen=max(1, self.bot.settings.qwen_context_messages or 1)),
                    )
                    context_snapshot = tuple(history) if self.bot.settings.qwen_context_messages else ()
                    if self.bot.settings.qwen_context_messages and message.content:
                        author = getattr(message.author, "display_name", None) or message.author.name
                        compact = " ".join((message.content or "").split())
                        if compact:
                            history.append(f"{author}: {compact[:700]}")
                    if not previously_seen and self._room_versions.get(key) == 1:
                        self._room_dispatch_inputs.set(key, (message, context_snapshot))
                    self._room_dispatch_wake.set()
                else:
                    log.warning(
                        "Skipping translation-room message %s: content length %d exceeds MAX_TRANSLATION_CHARS",
                        message.id,
                        len(message.content or ""),
                    )
            # Room channels do not also run legacy same-channel passive rules.
            return

        # Existing same-channel passive translation remains available outside rooms.
        user_settings = await self.bot.store.get_user(message.author.id)
        if user_settings.opt_out:
            return
        if not message.content:
            return
        if not is_translatable_message(message.content, self.bot.settings.passive_min_chars):
            return
        if len(message.content) > self.bot.settings.max_passive_message_chars:
            return

        rule = await self.bot.store.get_channel_rule(message.guild.id, message.channel.id)
        if rule is None and isinstance(message.channel, discord.Thread) and message.channel.parent_id:
            rule = await self.bot.store.get_channel_rule(message.guild.id, message.channel.parent_id)
        if rule is None or not rule.enabled:
            return
        if message.author.bot and not rule.translate_bots:
            return
        self._spawn(self._process_passive(message, rule))

    # -------------------------------------------------------------------------
    # Bidirectional/multilingual translation rooms
    # -------------------------------------------------------------------------

    async def _room_dispatch_loop(self) -> None:
        """Bounded source batches; unrelated destinations never share a send claim."""
        await self.bot.wait_until_ready()
        while not self.bot.is_closed():
            try:
                if self.bot.is_ready():
                    ready = await self.bot.store.ready_room_deliveries(time.time())
                    batches = defaultdict(list)
                    for delivery in ready:
                        if delivery.key[:3] not in self._room_dispatch_jobs:
                            batches[delivery.key[:3]].append(delivery)
                    capacity = max(0, min(8, self.bot.settings.max_passive_jobs) - len(self._room_dispatch_jobs))
                    for key, deliveries in list(batches.items())[:capacity]:
                        task = asyncio.create_task(self._dispatch_room_batch(key, deliveries))
                        self._room_dispatch_jobs[key] = task
                        task.add_done_callback(lambda completed, k=key: self._room_dispatch_done(k, completed))
            except Exception:
                log.exception("Room delivery dispatcher scan failed")
            try:
                await asyncio.wait_for(self._room_dispatch_wake.wait(), timeout=1.0)
            except TimeoutError:
                pass
            self._room_dispatch_wake.clear()

    def _room_dispatch_done(self, key: tuple[int, int, int], task: asyncio.Task) -> None:
        self._room_dispatch_jobs.pop(key, None)
        self._consume_background_task(task)
        self._room_dispatch_wake.set()

    async def _dispatch_room_batch(self, key: tuple[int, int, int], deliveries: list[RoomDelivery]) -> None:
        guild_id, channel_id, message_id = key
        try:
            if self._room_deleted.get(key):
                await self.bot.store.cancel_pending_room_deliveries(key)
                return
            if not self.bot.guild_access_allowed(guild_id) or self.bot.get_guild(guild_id) is None:
                return
            room = await self.bot.store.get_translation_room_for_channel(guild_id, channel_id)
            if room is None or not room.enabled:
                return
            version = self._room_versions.setdefault(key, 1)
            cached = self._room_dispatch_inputs.get(key) if version == 1 and all(d.attempts == 0 for d in deliveries) else None
            context = ()
            if cached is not None:
                message, context = cached
            else:
                channel = self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
                message = await channel.fetch_message(message_id)
            if message.webhook_id is not None or message.author.bot or (await self.bot.store.get_user(message.author.id)).opt_out:
                await self.bot.store.cancel_pending_room_deliveries(key)
                return
            if not self._room_delivery_current(key, version):
                return
            members = await self.bot.store.list_translation_room_channels(room.room_id)
            queued = {d.destination_channel_id: d for d in deliveries if d.room_id == room.room_id}
            await self._broadcast_room_message(
                message, room, members, context=context, version=version, queued_deliveries=queued,
            )
        except discord.NotFound as exc:
            if getattr(exc, "code", None) == 10008:
                await self._handle_room_delete(*key)
            else:
                log.warning("Could not resolve original for room delivery %s", key)
        except Exception:
            log.exception("Room delivery batch failed for %s", key)
        finally:
            # Only still-pending rows are deferred; claimed/finished/uncertain rows
            # are not blindly retried by this path.
            for delivery in deliveries:
                await self.bot.store.defer_room_delivery(delivery.key, time.time())

    async def _deliver_queued_room_copy(self, message, room, member, delivery: RoomDelivery, **kwargs) -> bool:
        key = delivery.key
        lock = self._room_delivery_locks.setdefault(key, asyncio.Lock())
        claim = None
        possibly_sent = 0

        async def before_send(index: int, total: int) -> bool:
            nonlocal claim, possibly_sent
            if not self._room_delivery_current(key[:3], kwargs.get("version")):
                return False
            if claim is None:
                claim = await self.bot.store.claim_room_delivery(key[0], key[3], time.time(), key)
            if claim is None or not await self.bot.store.room_delivery_scope_active(claim):
                return False
            if index == 0 and not await self.bot.store.prepare_room_delivery_parts(key, total):
                return False
            if (not self.bot.guild_access_allowed(key[0])
                    or not self._room_delivery_current(key[:3], kwargs.get("version"))):
                return False
            possibly_sent += 1
            return True

        async def on_accepted(index: int, message_id: int) -> None:
            async with self._room_group_lock(key[:3]):
                if not await self.bot.store.acknowledge_room_delivery_part(key, index, message_id):
                    raise RuntimeError("Could not persist acknowledged Discord message ID")

        def on_rejected() -> None:
            nonlocal possibly_sent
            possibly_sent -= 1

        async with lock:
            try:
                delivered = await self._send_pretranslated_room_copy(
                    message, room, member, before_send=before_send, on_rejected=on_rejected,
                    on_accepted=on_accepted, **kwargs,
                )
                if claim is not None:
                    async with self._room_group_lock(key[:3]):
                        if await self.bot.store.finish_mapped_room_delivery(key):
                            return bool(delivered)
            except asyncio.CancelledError:
                # Startup recovery quarantines any sending row after interruption.
                raise
            except discord.HTTPException as exc:
                log.warning("Queued Discord delivery failed for %s: %s", key, exc)
            except Exception:
                log.exception("Queued room delivery failed for %s", key)
            if claim is not None:
                if possibly_sent:
                    async with self._room_group_lock(key[:3]):
                        if await self.bot.store.finish_mapped_room_delivery(key):
                            return False
                        await self.bot.store.mark_room_delivery_uncertain(key)
                else:
                    if not await self.bot.store.retry_room_delivery(key, time.time() + min(60, 2 ** min(claim.attempts, 6))):
                        await self.bot.store.mark_room_delivery_uncertain(key)
            return False

    async def _broadcast_room_message(
        self,
        message: discord.Message,
        room: TranslationRoom,
        members: list[TranslationRoomChannel],
        *,
        context: tuple[str, ...] = (),
        version: int | None = None,
        replace_existing: bool = False,
        queued_deliveries: dict[int, RoomDelivery] | None = None,
    ) -> bool | None:
        """Broadcast one human message with a hard first-visible experience.

        The cloud/local fast race and contextual quality provider start together.
        Quality is allowed to win the first-visible race when it is genuinely fast;
        otherwise ready targets are used at the soft deadline. Unresolved foreign
        targets remain pending without displaying untranslated content. Existing
        webhook messages converge in place as better results arrive.
        """
        if not room.enabled or not self.bot.guild_access_allowed(message.guild.id):
            return
        pipeline_started = time.perf_counter()
        version_key = (message.guild.id, message.channel.id, message.id)
        if self._room_deleted.get(version_key):
            return
        if version is None:
            version = self._room_versions.get(version_key, 0) + 1
            self._room_versions[version_key] = version
        if not self._room_delivery_current(version_key, version):
            return

        source_member = next(
            (member for member in members if member.enabled and member.channel_id == message.channel.id),
            None,
        )
        # Only a currently enabled member can originate conversation traffic.
        if source_member is None:
            return
        fallback_language = source_member.language
        destinations = [
            member for member in members
            if member.enabled and member.channel_id != message.channel.id
            and (queued_deliveries is None or member.channel_id in queued_deliveries)
        ]
        if not destinations:
            return True
        resolution = await self._resolve_room_source_language(message, fallback_language)

        log.debug(
            "Room source resolved message %s in channel %s as %s via %s (fallback=%s, confidence=%s, margin=%s)",
            message.id, message.channel.id, resolution.language, resolution.method, fallback_language,
            f"{resolution.confidence:.3f}" if resolution.confidence is not None else "n/a",
            f"{resolution.margin:.3f}" if resolution.margin is not None else "n/a",
        )

        # Media and external emoji preparation overlap the translation race. A slow
        # attachment download is never allowed to hold translated text hostage.
        media_task = asyncio.create_task(self._prepare_room_attachments(message))
        emoji_task = asyncio.create_task(self.bot.app_emojis.prewarm(message.content or ""))

        content = message.content or ""
        translatable = bool(content and is_translatable_message(content, 1))
        # Same-language views do not need a provider call or a pending translation.
        unique_targets = list(dict.fromkeys(
            member.language for member in destinations if member.language != resolution.language
        ))
        fast_job = None
        quality_task: asyncio.Task | None = None
        translations: dict = {}
        if translatable:
            for target in unique_targets:
                cached = self._room_translation_cache.get((version_key, version, content, target))
                if self._valid_room_translation(cached, target):
                    translations[target] = cached
            unique_targets = [target for target in unique_targets if target not in translations]

        if translatable and unique_targets:
            if self.bot.engine.should_refine_room_message(
                content, resolution_method=resolution.method, context=context
            ):
                # Gemini is remote and can sometimes beat even the fast provider.
                # Local Qwen fallback inside refine_many waits until local FastMT is
                # idle, so it cannot steal CPU from the first-visible stage.
                quality_task = asyncio.create_task(
                    self.bot.engine.refine_many(
                        content, unique_targets, resolution.language, context=context
                    )
                )

            fast_job = self.bot.engine.start_translate_many_fast(
                content, unique_targets, resolution.language
            )
            fast_final = fast_job.final_task
            waiters = {task for task in (fast_final, quality_task) if task is not None}
            soft_deadline = time.monotonic() + self.bot.settings.first_visible_soft_deadline_seconds
            quality_initial: dict = {}

            while waiters:
                remaining = soft_deadline - time.monotonic()
                if remaining <= 0:
                    break
                done, pending = await asyncio.wait(
                    waiters, timeout=remaining, return_when=asyncio.FIRST_COMPLETED
                )
                # A per-target Google request may already have populated the fast
                # job even if another target remains outstanding.
                translations.update(fast_job.snapshot())
                if quality_task in done:
                    try:
                        quality_initial = quality_task.result() or {}
                    except Exception as exc:
                        log.debug("Early cloud quality task failed for message %s: %s", message.id, exc)
                        quality_initial = {}
                    # A completed quality result always outranks fast MT.
                    translations.update(quality_initial)
                if all(target in translations for target in unique_targets):
                    break
                if not done:
                    break
                waiters = pending

            # Capture any cloud target that completed immediately before the deadline.
            translations.update(fast_job.snapshot())
            if quality_task is not None and quality_task.done():
                try:
                    translations.update(quality_task.result() or {})
                except Exception:
                    pass

        # Prefer attachment bytes only when they are already available. Otherwise
        # use Discord CDN links in the first copy and let conversation text flow.
        if message.attachments or media_task.done():
            try:
                # Reads already have a bounded timeout and run concurrently with translation.
                prepared_attachments = await media_task
            except Exception:
                prepared_attachments = self._attachment_link_fallbacks(message)
        else:
            prepared_attachments = self._attachment_link_fallbacks(message)
            media_task.add_done_callback(self._consume_background_task)

        # Usually the translation race has already given external emoji time to be
        # cloned. We do not explicitly wait here; rewrite() will be instant for the
        # warmed/common case and preserves graphical custom emoji semantics.
        if not emoji_task.done():
            emoji_task.add_done_callback(self._consume_background_task)

        if not self._room_delivery_current(version_key, version):
            if fast_job is not None:
                fast_job.final_task.add_done_callback(self._consume_background_task)
            if quality_task is not None:
                quality_task.add_done_callback(self._consume_background_task)
            return

        jobs = []
        unresolved = False
        for destination_member in destinations:
            if destination_member.channel_id == message.channel.id:
                continue
            if translatable and destination_member.language != resolution.language:
                result = translations.get(destination_member.language)
                if not self._valid_room_translation(result, destination_member.language):
                    unresolved = True
                    continue
                rendered = result.translated
                translated = result.source != result.target
            else:
                rendered = content
                translated = False

            rendered = await self.bot.app_emojis.rewrite(rendered)
            kwargs = dict(rendered=rendered, translated=translated,
                          prepared_attachments=prepared_attachments, version=version,
                          replace_existing=replace_existing)
            if queued_deliveries is not None:
                jobs.append(self._deliver_queued_room_copy(
                    message, room, destination_member, queued_deliveries[destination_member.channel_id], **kwargs,
                ))
            else:
                jobs.append(self._safe_send_pretranslated_room_copy(message, room, destination_member, **kwargs))

        delivered = await asyncio.gather(*jobs)
        first_visible_ms = (time.perf_counter() - pipeline_started) * 1000.0
        self.bot.engine.record_performance("room_first_visible", first_visible_ms)

        if any(item.data is None for item in prepared_attachments):
            self._spawn(self._promote_room_attachments(
                message, destinations, prepared_attachments, version_key, version,
            ))

        if translatable and fast_job is not None:
            self._spawn(
                self._finish_room_message(
                    message,
                    destinations,
                    fast_job=fast_job,
                    quality_task=quality_task,
                    initial_translations=translations,
                    prepared_attachments=prepared_attachments,
                    version_key=version_key,
                    version=version,
                    pipeline_started=pipeline_started,
                )
            )

        return not unresolved and all(delivered) and self._room_delivery_current(version_key, version)

    @staticmethod
    def _consume_background_task(task: asyncio.Task) -> None:
        try:
            task.result()
        except (asyncio.CancelledError, Exception):
            pass

    @staticmethod
    def _attachment_link_fallbacks(message: discord.Message) -> tuple[PreparedAttachment, ...]:
        return tuple(
            PreparedAttachment(
                filename=attachment.filename,
                spoiler=attachment.is_spoiler(),
                url=attachment.url,
                data=None,
                description=getattr(attachment, "description", None),
            )
            for attachment in message.attachments
        )

    @staticmethod
    def _translation_tier(result) -> int:
        """Quality ordering prevents a late fast result from downgrading Gemini/Qwen."""
        if result is None:
            return 0
        engine = (getattr(result, "engine", "") or "").lower()
        if "safety mirror" in engine or "temporarily unavailable" in engine:
            return 0
        if "gemini" in engine or "translation llm" in engine or "qwen semantic" in engine:
            return 2
        return 1

    def _valid_room_translation(self, result, target: str) -> bool:
        return bool(result is not None and self._translation_tier(result) > 0
                    and result.target == target and result.translated.strip())

    def _remember_room_results(self, message, version_key, version, results: dict) -> None:
        if not self._room_delivery_current(version_key, version):
            return
        for target, result in results.items():
            if not self._valid_room_translation(result, target):
                continue
            key = (version_key, version, message.content or "", target)
            old = self._room_translation_cache.get(key)
            if self._translation_tier(result) >= self._translation_tier(old):
                self._room_translation_cache.set(key, result)

    async def _promote_room_attachments(
        self, message: discord.Message, destinations: list[TranslationRoomChannel],
        prepared: tuple[PreparedAttachment, ...], key: tuple[int, int, int], version: int,
    ) -> None:
        """One bounded retry for temporary download failures, without reposting."""
        missing = [item for item in prepared if item.data is None]
        if not missing or message.stickers or not self._room_delivery_current(key, version):
            return
        expected = tuple(attachment_fallback(item.filename, item.url, spoiler=item.spoiler) for item in missing)
        refreshed = await self._prepare_room_attachments(message)
        by_url = {item.url: item for item in refreshed}
        recovered = [by_url.get(item.url) for item in missing]
        if any(item is None or item.data is None for item in recovered):
            return

        for member in destinations:
            destination_id = member.channel_id
            media_key = (key, version, destination_id)
            lock = self._room_delivery_locks.setdefault((*key, destination_id), asyncio.Lock())
            async with lock, self._room_group_lock(key):
                if not self._room_delivery_current(key, version):
                    return
                if self._room_media_fallbacks.get(media_key) != expected:
                    continue
                if not await self._room_route_active(key, destination_id, member.room_id, member.language):
                    continue
                if await self.bot.store.has_room_deliveries(key, destination_id):
                    continue
                if destination_id in await self.bot.store.terminal_room_destinations(key):
                    continue
                links = await self.bot.store.get_bridge_message_links_for_destination(*key, destination_id)
                if len(links) != 1:
                    continue
                files = []
                try:
                    channel = self.bot.get_channel(destination_id) or await self.bot.fetch_channel(destination_id)
                    webhook = await self.bot.bridge_webhooks.ensure(channel)
                    copy = await webhook.fetch_message(links[0].translated_message_id)
                    suffix = "\n".join(expected)
                    content = copy.content or ""
                    if content == suffix:
                        content = ""
                    elif content.endswith("\n" + suffix):
                        content = content[:-len(suffix)]
                        if not content.endswith("\n\n"):
                            content = content[:-1]
                    else:
                        continue
                    files, _ = self._files_from_prepared(tuple(recovered))
                    if len(copy.attachments) + len(files) > 10:
                        continue
                    if not await self._room_route_active(key, destination_id, member.room_id, member.language):
                        continue
                    if not self._room_delivery_current(key, version):
                        return
                    edited = await webhook.edit_message(
                        copy.id, content=content or None, attachments=[*copy.attachments, *files],
                        allowed_mentions=discord.AllowedMentions.none(),
                    )
                    self._room_media_fallbacks.set(media_key, ())
                    await self._sync_copy_preview_flag(
                        key, destination_id, edited,
                        suppress=bool(getattr(getattr(message, "flags", None), "suppress_embeds", False)),
                        room_id=member.room_id, language=member.language, version=version,
                    )
                except (discord.HTTPException, discord.Forbidden, discord.NotFound, OSError) as exc:
                    log.debug("Could not upgrade room attachment for %s: %s", media_key, exc)
                finally:
                    for file in files:
                        file.close()

    async def _finish_room_message(
        self,
        message: discord.Message,
        destinations: list[TranslationRoomChannel],
        *,
        fast_job,
        quality_task: asyncio.Task | None,
        initial_translations: dict,
        prepared_attachments: tuple[PreparedAttachment, ...],
        version_key: tuple[int, int, int],
        version: int,
        pipeline_started: float,
    ) -> None:
        """Converge pending/fast webhook copies to the best result in place."""
        current = dict(initial_translations)

        try:
            fast_results = await fast_job.final()
        except Exception as exc:
            log.debug("Late fast translation failed for message %s: %s", message.id, exc)
            fast_results = {}
        if fast_results and self._room_versions.get(version_key) == version:
            self._remember_room_results(message, version_key, version, fast_results)
            await self._apply_room_translation_updates(
                message,
                destinations,
                updates=fast_results,
                current=current,
                prepared_attachments=prepared_attachments,
                version_key=version_key,
                version=version,
                metric="room_fast_finalized",
                pipeline_started=pipeline_started,
            )
            for target, result in fast_results.items():
                previous = current.get(target)
                if previous is None or self._translation_tier(result) >= self._translation_tier(previous):
                    current[target] = result

        if quality_task is not None:
            try:
                refined = await quality_task
            except Exception as exc:
                log.debug("Background quality translation failed for message %s: %s", message.id, exc)
                refined = {}
            if refined and self._room_versions.get(version_key) == version:
                self._remember_room_results(message, version_key, version, refined)
                await self._apply_room_translation_updates(
                    message,
                    destinations,
                    updates=refined,
                    current=current,
                    prepared_attachments=prepared_attachments,
                    version_key=version_key,
                    version=version,
                    metric="room_final_quality",
                    pipeline_started=pipeline_started,
                )

    async def _apply_room_translation_updates(
        self,
        message: discord.Message,
        destinations: list[TranslationRoomChannel],
        *,
        updates: dict,
        current: dict,
        prepared_attachments: tuple[PreparedAttachment, ...],
        version_key: tuple[int, int, int],
        version: int,
        metric: str,
        pipeline_started: float,
    ) -> None:
        edited = 0
        for destination_member in destinations:
            if self._room_versions.get(version_key) != version:
                return
            if destination_member.channel_id == message.channel.id:
                continue
            if not await self._room_route_active(
                version_key, destination_member.channel_id, destination_member.room_id, destination_member.language,
            ):
                continue
            if await self.bot.store.has_room_deliveries(version_key, destination_member.channel_id):
                continue
            if destination_member.channel_id in await self.bot.store.terminal_room_destinations(version_key):
                continue
            result = updates.get(destination_member.language)
            if not self._valid_room_translation(result, destination_member.language):
                continue
            previous = current.get(destination_member.language)
            if previous is not None:
                if self._translation_tier(result) < self._translation_tier(previous):
                    continue
                if result.translated.strip() == previous.translated.strip():
                    continue

            lock = self._room_delivery_locks.setdefault((*version_key, destination_member.channel_id), asyncio.Lock())
            async with lock:
                rendered = await self.bot.app_emojis.rewrite(result.translated)
                reply_preview = await self._room_reply_preview(
                    message, destination_member.channel_id, destination_member.room_id, destination_member.language,
                )

                fallback_lines = []
                if prepared_attachments:
                    actual = self._room_media_fallbacks.get(
                        (version_key, version, destination_member.channel_id),
                    )
                    if actual is None:
                        continue  # Never risk removing an already delivered file URL.
                    fallback_lines = list(actual)
                if message.stickers:
                    for sticker in message.stickers:
                        url = getattr(sticker, "url", None)
                        fallback_lines.append(str(url) if url else f"[Sticker: {sticker.name}]")
                if fallback_lines:
                    suffix = "\n".join(fallback_lines)
                    rendered = f"{rendered}\n{suffix}".strip() if rendered else suffix

                chunks = room_chunks(rendered, reply_preview, BRIDGE_CONTENT_LIMIT)
                destination = self.bot.get_channel(destination_member.channel_id)
                if destination is None:
                    try:
                        destination = await self.bot.fetch_channel(destination_member.channel_id)
                    except discord.HTTPException:
                        continue
                try:
                    webhook = await self.bot.bridge_webhooks.ensure(destination)
                    username = (getattr(message.author, "display_name", None) or message.author.name or "Discord user")[:80]
                    avatar = getattr(getattr(message.author, "display_avatar", None), "url", None)
                    ids = await self._edit_existing_room_copy(
                        version_key, destination_member.channel_id, webhook, chunks, None,
                        username=username, avatar=avatar, version=version,
                        room_id=destination_member.room_id, language=destination_member.language,
                        send_flags={
                            "silent": True,  # Refinement-created parts should not notify again.
                            "suppress_embeds": bool(getattr(getattr(message, "flags", None), "suppress_embeds", False))
                            or any(item.spoiler and attachment_fallback(item.filename, item.url, spoiler=True) in fallback_lines
                                   for item in prepared_attachments),
                        },
                    )
                    if ids and self._room_delivery_current(version_key, version):
                        await self._after_room_copy_delivery(
                            message, destination_member.channel_id, ids, reply_preview,
                            translated=False, version=version,
                            room_id=destination_member.room_id, language=destination_member.language,
                        )
                        edited += 1
                except (discord.NotFound, discord.Forbidden, discord.HTTPException) as exc:
                    log.debug(
                        "Could not apply %s update for message %s -> channel %s: %s",
                        metric, message.id, destination_member.channel_id, exc,
                    )

        if edited:
            elapsed_ms = (time.perf_counter() - pipeline_started) * 1000.0
            self.bot.engine.record_performance(metric, elapsed_ms)
            log.debug(
                "%s updated %d translated view(s) for message %s in %.0f ms total",
                metric, edited, message.id, elapsed_ms,
            )

    async def _room_route_active(
        self, key: tuple[int, int, int], destination_channel_id: int,
        room_id: int, language: str,
    ) -> bool:
        return (self.bot.guild_access_allowed(key[0]) and await self.bot.store.room_route_active(
            key[0], key[1], destination_channel_id, room_id, language,
        ) and self.bot.guild_access_allowed(key[0]))

    async def _safe_send_pretranslated_room_copy(
        self,
        message: discord.Message,
        room: TranslationRoom,
        destination_member: TranslationRoomChannel,
        **kwargs,
    ) -> bool:
        if not self.bot.guild_access_allowed(message.guild.id):
            return False
        key = (message.guild.id, message.channel.id, message.id, destination_member.channel_id)
        lock = self._room_delivery_locks.setdefault(key, asyncio.Lock())
        try:
            async with lock:
                return bool(await self._send_pretranslated_room_copy(message, room, destination_member, **kwargs))
        except TranslationError as exc:
            await self.bot.store.record_usage(message.guild.id, len(message.content or ""), error=True)
            log.warning(
                "Translation-room failure for message %s -> channel %s: %s",
                message.id, destination_member.channel_id, exc,
            )
        except discord.Forbidden as exc:
            destination = self.bot.get_channel(destination_member.channel_id)
            missing = self._missing_room_permissions(destination) if destination is not None else []
            log.warning(
                "Translation room permission failure for message %s -> channel %s (%s); missing=%s; Discord=%s",
                message.id, destination_member.channel_id, getattr(destination, "name", "unresolved"),
                ", ".join(missing) if missing else "none visible / webhook may be stale", exc,
            )
        except discord.HTTPException as exc:
            log.warning(
                "Discord delivery failed for translation-room message %s -> %s: %s",
                message.id, destination_member.channel_id, exc,
            )
        except Exception:
            log.exception(
                "Unexpected translation-room error for message %s -> channel %s",
                message.id, destination_member.channel_id,
            )

        return False

    async def _resolve_room_source_language(
        self,
        message: discord.Message,
        fallback_language: str,
    ) -> RoomSourceResolution:
        content = message.content or ""
        if not content or not is_translatable_message(content, 1):
            return RoomSourceResolution(fallback_language, "channel_fallback")

        # Language ID has no useful signal for common one-token chat noise. Skip
        # statistical detection entirely so a confident-but-spurious label cannot
        # turn "hahahaha"/"lol" into the wrong language.
        if is_ambiguous_chat_noise(content):
            return RoomSourceResolution(fallback_language, "chat_fallback")

        # First use Lingua's normal minimum-distance detector. This handles normal
        # prose and most short messages without any room-specific assumptions.
        try:
            detected = await self.bot.engine.detect_language(content)
            return RoomSourceResolution(detected, "detected")
        except LanguageDetectionError:
            pass

        # If a tiny message uses a distinctive Unicode script, trust that script.
        # This rescues things such as Korean ㅋㅋㅋㅋ, Japanese kana, Greek, Thai,
        # Armenian, etc., without misclassifying ambiguous Arabic/Cyrillic scripts.
        script_language = strong_script_language(content)
        if script_language:
            return RoomSourceResolution(script_language, "script")

        # Lingua exposes probability values even when minimum-relative-distance
        # classification returns None. Accept only strong guesses; conservative
        # thresholds deliberately reject Latin chat noise such as "hahahaha".
        try:
            guess = await self.bot.engine.detect_language_guess(content)
        except LanguageDetectionError:
            guess = None
        if guess and confidence_guess_is_reliable(content, guess.confidence, guess.margin):
            return RoomSourceResolution(
                guess.language,
                "confidence",
                guess.confidence,
                guess.margin,
            )

        # Final fallback: the channel's configured display language. For #general
        # that is English, so low-information slang never becomes a detection error.
        return RoomSourceResolution(fallback_language, "channel_fallback")

    def _missing_room_permissions(self, channel) -> list[str]:
        if channel is None:
            return []
        guild = getattr(channel, "guild", None)
        if guild is None or not hasattr(channel, "permissions_for"):
            return []
        member = guild.me or (guild.get_member(self.bot.user.id) if self.bot.user else None)
        if member is None:
            return []
        perms = channel.permissions_for(member)
        checks = [
            (perms.view_channel, "View Channel"),
            (perms.send_messages, "Send Messages"),
            (perms.read_message_history, "Read Message History"),
            (perms.add_reactions, "Add Reactions"),
            (perms.embed_links, "Embed Links"),
            (perms.attach_files, "Attach Files"),
            (perms.manage_webhooks, "Manage Webhooks"),
            (perms.manage_messages, "Manage Messages"),
        ]
        return [name for allowed, name in checks if not allowed]

    async def _prepare_room_attachments(self, message: discord.Message) -> tuple[PreparedAttachment, ...]:
        async def read_one(attachment: discord.Attachment) -> PreparedAttachment:
            try:
                data = await asyncio.wait_for(
                    attachment.read(use_cached=True),
                    timeout=self.bot.settings.room_attachment_prefetch_timeout_seconds,
                )
            except (TimeoutError, discord.HTTPException, discord.NotFound, discord.Forbidden, OSError) as exc:
                log.debug("Could not prefetch attachment %s without delaying the room: %s", attachment.id, exc)
                data = None
            return PreparedAttachment(
                filename=attachment.filename,
                spoiler=attachment.is_spoiler(),
                url=attachment.url,
                data=data,
                description=getattr(attachment, "description", None),
            )

        if not message.attachments:
            return ()
        return tuple(await asyncio.gather(*(read_one(a) for a in message.attachments)))

    @staticmethod
    def _files_from_prepared(
        prepared: tuple[PreparedAttachment, ...],
        *,
        force_links: bool = False,
    ) -> tuple[list[discord.File], list[str]]:
        files: list[discord.File] = []
        fallback_lines: list[str] = []
        for item in prepared:
            if force_links or item.data is None:
                fallback_lines.append(attachment_fallback(item.filename, item.url, spoiler=item.spoiler))
                continue
            files.append(
                discord.File(
                    io.BytesIO(item.data),
                    filename=item.filename,
                    spoiler=item.spoiler,
                    description=item.description,
                )
            )
        return files, fallback_lines

    async def _send_pretranslated_room_copy(
        self,
        message: discord.Message,
        room: TranslationRoom,
        destination_member: TranslationRoomChannel,
        *,
        rendered: str,
        translated: bool,
        prepared_attachments: tuple[PreparedAttachment, ...],
        retry_stale_webhook: bool = True,
        force_attachment_links: bool = False,
        version: int | None = None,
        replace_existing: bool = False,
        before_send=None,
        on_rejected=None,
        on_accepted=None,
    ) -> bool:
        if destination_member.channel_id == message.channel.id:
            return False
        key = (message.guild.id, message.channel.id, message.id)
        room_id = destination_member.room_id
        if not self._room_delivery_current(key, version) or not await self._room_route_active(
            key, destination_member.channel_id, room_id, destination_member.language,
        ):
            return False
        destination = self.bot.get_channel(destination_member.channel_id)
        if destination is None:
            destination = await self.bot.fetch_channel(destination_member.channel_id)
        if not hasattr(destination, "create_webhook"):
            log.warning("Translation-room destination %s cannot host a webhook", destination_member.channel_id)
            return False

        reply_preview = await self._room_reply_preview(
                message, destination_member.channel_id, destination_member.room_id, destination_member.language,
            )
        body = rendered

        files, fallback_attachment_lines = self._files_from_prepared(
            prepared_attachments, force_links=force_attachment_links
        )
        if fallback_attachment_lines:
            suffix = "\n".join(fallback_attachment_lines)
            body = f"{body}\n{suffix}".strip() if body else suffix

        if message.stickers:
            sticker_lines = []
            for sticker in message.stickers:
                url = getattr(sticker, "url", None)
                sticker_lines.append(str(url) if url else f"[Sticker: {sticker.name}]")
            suffix = "\n".join(sticker_lines)
            body = f"{body}\n{suffix}".strip() if body else suffix

        chunks = room_chunks(body, reply_preview, BRIDGE_CONTENT_LIMIT)
        webhook = await self.bot.bridge_webhooks.ensure(destination)
        username = (getattr(message.author, "display_name", None) or message.author.name or "Discord user")[:80]
        avatar = getattr(getattr(message.author, "display_avatar", None), "url", None)

        media_key = (key, version, destination_member.channel_id)
        flags = getattr(message, "flags", None)
        send_flags = {
            "silent": bool(getattr(flags, "suppress_notifications", False)),
            "suppress_embeds": bool(getattr(flags, "suppress_embeds", False)) or any(
                item.spoiler and (force_attachment_links or item.data is None)
                for item in prepared_attachments
            ),
        }
        if replace_existing:
            try:
                existing_ids = await self._edit_existing_room_copy(
                    key, destination_member.channel_id, webhook, chunks, files,
                    username=username, avatar=avatar, version=version,
                    room_id=room_id, language=destination_member.language,
                    prepared_attachments=prepared_attachments, force_attachment_links=force_attachment_links,
                    send_flags=send_flags,
                )
            except discord.NotFound:
                raise
            except discord.HTTPException as exc:
                if not files or force_attachment_links or getattr(exc, "status", None) not in (400, 413):
                    raise
                for item in files:
                    item.close()
                return await self._send_pretranslated_room_copy(
                    message, room, destination_member, rendered=rendered, translated=translated,
                    prepared_attachments=prepared_attachments, retry_stale_webhook=retry_stale_webhook,
                    force_attachment_links=True, version=version, replace_existing=True,
                )
            if existing_ids is not None:
                if existing_ids:
                    self._room_media_fallbacks.set(media_key, tuple(fallback_attachment_lines))
                await self._after_room_copy_delivery(
                    message, destination_member.channel_id, existing_ids, reply_preview,
                    translated=translated, version=version,
                    room_id=room_id, language=destination_member.language,
                )
                return bool(existing_ids) and self.bot.guild_access_allowed(key[0]) and self._room_delivery_current(key, version)

        sent_ids: list[int] = []
        try:
            for index, piece in enumerate(chunks):
                kwargs = {
                    "content": piece or None,
                    "username": username,
                    "avatar_url": str(avatar) if avatar else None,
                    "allowed_mentions": discord.AllowedMentions.none(),
                    "wait": True,
                    **send_flags,
                }
                if index == 0:
                    if files:
                        kwargs["files"] = files
                if not await self._room_route_active(key, destination_member.channel_id, room_id, destination_member.language):
                    break
                if not self._room_delivery_current(key, version):
                    break
                if before_send is not None and not await before_send(index, len(chunks)):
                    break
                try:
                    # Bound only the network request, not SQLite claim/receipt
                    # commits. A timeout after starting a send is uncertain.
                    if before_send is not None:
                        async with asyncio.timeout(60):
                            sent = await webhook.send(**kwargs)
                    else:
                        sent = await webhook.send(**kwargs)
                except (discord.NotFound, discord.HTTPException) as exc:
                    # Only an explicit rejection from the send call itself proves
                    # that this attempt created no message. Later errors do not.
                    if on_rejected is not None and getattr(exc, "status", None) in (400, 401, 403, 404, 413):
                        on_rejected()
                    raise
                if sent is not None:
                    sent_ids.append(sent.id)
                    if on_accepted is not None:
                        await on_accepted(index, sent.id)
                elif on_accepted is not None:
                    raise RuntimeError("Discord returned no message ID for a queued send")
        except discord.NotFound as exc:
            if sent_ids:
                if on_accepted is None:
                    await self._retain_partial_room_delivery(key, destination_member.channel_id, sent_ids)
                raise
            if retry_stale_webhook and getattr(exc, "code", None) == 10015 and self._room_delivery_current(key, version):
                await self.bot.bridge_webhooks.invalidate(message.guild.id, destination_member.channel_id)
                return await self._send_pretranslated_room_copy(
                    message, room, destination_member, rendered=rendered, translated=translated,
                    prepared_attachments=prepared_attachments, retry_stale_webhook=False,
                    force_attachment_links=force_attachment_links, version=version,
                    replace_existing=replace_existing, before_send=before_send, on_rejected=on_rejected,
                    on_accepted=on_accepted,
                )
            raise
        except discord.HTTPException as exc:
            if sent_ids:
                if on_accepted is None:
                    await self._retain_partial_room_delivery(key, destination_member.channel_id, sent_ids)
                raise
            if files and not force_attachment_links and getattr(exc, "status", None) in (400, 413):
                for item in files:
                    item.close()
                log.warning(
                    "Attachment upload failed for room message %s -> %s; retrying with attachment links: %s",
                    message.id, destination_member.channel_id, exc,
                )
                return await self._send_pretranslated_room_copy(
                    message, room, destination_member, rendered=rendered, translated=translated,
                    prepared_attachments=prepared_attachments, retry_stale_webhook=retry_stale_webhook,
                    force_attachment_links=True, version=version, replace_existing=replace_existing,
                    before_send=before_send, on_rejected=on_rejected, on_accepted=on_accepted,
                )
            raise

        if sent_ids and len(sent_ids) == len(chunks):
            self._room_media_fallbacks.set(media_key, tuple(fallback_attachment_lines))

        if on_accepted is not None:
            # Every returned ID is already durable. Keep it visible to deletion
            # and edit recovery; never replace the acknowledged mapping wholesale.
            if sent_ids and not self._room_deleted.get(key) and not self._room_delivery_current(key, version):
                await self.bot.store.mark_pending_room_edit(*key)
            await self._after_room_copy_delivery(
                message, destination_member.channel_id, sent_ids, reply_preview,
                translated=translated, version=version, room_id=room_id, language=destination_member.language,
            )
            return len(sent_ids) == len(chunks) and self._room_delivery_current(key, version)

        retained = False
        async with self._room_group_lock(key):
            allowed = await self._room_route_active(key, destination_member.channel_id, room_id, destination_member.language)
            current = allowed and self._room_delivery_current(key, version)
            if current and sent_ids:
                await self.bot.store.replace_bridge_message_links(
                    *key, destination_member.channel_id, sent_ids,
                )
            elif sent_ids and allowed and not self._room_deleted.get(key) and version is not None:
                # An edit can arrive while the first webhook request is in flight.
                # Keep its IDs for the newer generation to edit, rather than repost.
                existing = await self.bot.store.get_bridge_message_links_for_destination(
                    *key, destination_member.channel_id,
                )
                if not existing:
                    await self.bot.store.replace_bridge_message_links(
                        *key, destination_member.channel_id, sent_ids,
                    )
                    retained = True
        if not current and not retained:
            failed = await self._delete_room_webhook_messages(webhook, key[0], destination_member.channel_id, sent_ids)
            if failed and self._room_deleted.get(key):
                # A send can return after the deletion transaction already completed.
                # Retain any surviving late copies so reconnect recovery can remove them.
                async with self._room_group_lock(key):
                    existing = await self.bot.store.get_bridge_message_links_for_destination(
                        *key, destination_member.channel_id,
                    )
                    ids = list(dict.fromkeys([link.translated_message_id for link in existing] + failed))
                    await self.bot.store.mark_pending_room_deletion(*key, False)
                    await self.bot.store.replace_bridge_message_links(*key, destination_member.channel_id, ids)
            return False

        await self._after_room_copy_delivery(
            message, destination_member.channel_id, sent_ids, reply_preview,
            translated=translated, version=version,
            room_id=room_id, language=destination_member.language,
        )
        return len(sent_ids) == len(chunks) and self.bot.guild_access_allowed(key[0]) and self._room_delivery_current(key, version)

    async def _retain_partial_room_delivery(self, key: tuple[int, int, int], destination_channel_id: int, sent_ids: list[int]) -> None:
        # Acknowledge only IDs Discord returned. Never blindly resend an ambiguous
        # multipart request, and preserve known parts for subsequent reconciliation.
        async with self._room_group_lock(key):
            existing = await self.bot.store.get_bridge_message_links_for_destination(*key, destination_channel_id)
            ids = list(dict.fromkeys([link.translated_message_id for link in existing] + sent_ids))
            await self.bot.store.replace_bridge_message_links(*key, destination_channel_id, ids)
            if self._room_deleted.get(key):
                await self.bot.store.mark_pending_room_deletion(*key, False)
            else:
                await self.bot.store.mark_pending_room_edit(*key)

    async def _sync_copy_preview_flag(
        self, key: tuple[int, int, int], destination_channel_id: int, edited,
        *, suppress: bool, room_id: int, language: str, version: int | None,
    ) -> None:
        # The public webhook edit API has no suppress parameter. Use the
        # supported channel Message.edit moderation operation only on mismatch.
        flags = getattr(edited, "flags", None)
        if flags is None or not isinstance(getattr(flags, "suppress_embeds", None), bool):
            return
        if flags.suppress_embeds == suppress:
            return
        try:
            channel = self.bot.get_channel(destination_channel_id) or await self.bot.fetch_channel(destination_channel_id)
            copy = await channel.fetch_message(edited.id)
            if not self._room_delivery_current(key, version):
                return
            if not await self._room_route_active(key, destination_channel_id, room_id, language):
                return
            if not self._room_delivery_current(key, version):
                return
            if copy.webhook_id is not None and copy.flags.suppress_embeds != suppress:
                await copy.edit(suppress=suppress)
        except (discord.HTTPException, discord.Forbidden, discord.NotFound, AttributeError) as exc:
            log.debug("Could not synchronize link preview for %s: %s", key, exc)

    async def _edit_existing_room_copy(
        self, key: tuple[int, int, int], destination_channel_id: int, webhook,
        chunks: list[str], files: list[discord.File] | None, *, username: str, avatar,
        version: int | None, room_id: int, language: str,
        prepared_attachments: tuple[PreparedAttachment, ...] = (),
        force_attachment_links: bool = False,
        send_flags: dict | None = None,
    ) -> list[int] | None:
        """Reuse existing IDs, or recover a copy whose historical webhook disappeared."""
        missing_id = None
        async with self._room_group_lock(key):
            if not self._room_delivery_current(key, version):
                return []
            links = await self.bot.store.get_bridge_message_links_for_destination(
                *key, destination_channel_id,
            )
            if not links:
                return None
            ids = [link.translated_message_id for link in links]
            updated_ids = ids.copy()
            try:
                for index, piece in enumerate(chunks):
                    if not await self._room_route_active(key, destination_channel_id, room_id, language):
                        return []
                    if not self._room_delivery_current(key, version):
                        return []
                    kwargs = {"content": piece or None, "allowed_mentions": discord.AllowedMentions.none()}
                    if index < len(ids):
                        if index == 0 and files is not None:
                            kwargs["attachments"] = files
                        try:
                            edited = await webhook.edit_message(ids[index], **kwargs)
                        except discord.NotFound as exc:
                            if getattr(exc, "code", None) not in (10008, 10015):
                                raise
                            channel = self.bot.get_channel(destination_channel_id) or await self.bot.fetch_channel(destination_channel_id)
                            try:
                                mapped = await channel.fetch_message(ids[index])
                            except discord.NotFound as missing:
                                if getattr(missing, "code", None) != 10008:
                                    raise
                                missing_id = ids[index]
                                break
                            if mapped.webhook_id is None:
                                raise RuntimeError("Mapped message no longer has a webhook author.")
                            historical = await self.bot.bridge_webhooks.find_owned(channel, mapped.webhook_id)
                            if not await self._room_route_active(key, destination_channel_id, room_id, language):
                                return []
                            if not self._room_delivery_current(key, version):
                                return []
                            if index == 0 and files is not None:
                                kwargs["attachments"], _ = self._files_from_prepared(
                                    prepared_attachments, force_links=force_attachment_links,
                                )
                            if historical is not None:
                                edited = await historical.edit_message(ids[index], **kwargs)
                                if send_flags is not None:
                                    await self._sync_copy_preview_flag(
                                        key, destination_channel_id, edited,
                                        suppress=send_flags["suppress_embeds"], room_id=room_id,
                                        language=language, version=version,
                                    )
                                continue
                            # Refinement cannot reconstruct a media-only copy safely.
                            # Retry from the original with full media preparation instead.
                            if files is None:
                                await self.bot.store.mark_pending_room_edit(*key)
                                return []
                            webhook = await self.bot.bridge_webhooks.ensure_with_retry(channel)
                            if not await self._room_route_active(key, destination_channel_id, room_id, language):
                                return []
                            if not self._room_delivery_current(key, version):
                                return []
                            # The exact mapped copy exists but its webhook is gone.
                            # Delete it before replacement so confirmed failures never duplicate it.
                            internal_key = (key[0], destination_channel_id, ids[index])
                            self._room_internal_deletes.set(internal_key, True)
                            try:
                                await channel.get_partial_message(ids[index]).delete()
                            except (discord.Forbidden, discord.HTTPException, discord.NotFound):
                                self._room_internal_deletes.pop(internal_key)
                                raise
                            updated_ids.remove(ids[index])
                            if not await self._room_route_active(key, destination_channel_id, room_id, language):
                                return []
                            if not self._room_delivery_current(key, version):
                                return []
                            replacement = await webhook.send(
                                content=piece or None, username=username,
                                avatar_url=str(avatar) if avatar else None, wait=True,
                                allowed_mentions=discord.AllowedMentions.none(),
                                files=kwargs.get("attachments", []), **(send_flags or {}),
                            )
                            if replacement is None:
                                raise RuntimeError("Discord did not return a replacement message ID.")
                            updated_ids.insert(index, replacement.id)
                            edited = replacement
                        if send_flags is not None:
                            await self._sync_copy_preview_flag(
                                key, destination_channel_id, edited,
                                suppress=send_flags["suppress_embeds"], room_id=room_id,
                                language=language, version=version,
                            )
                    else:
                        sent = await webhook.send(
                            **kwargs, username=username, avatar_url=str(avatar) if avatar else None, wait=True,
                            **{**(send_flags or {}), "silent": True},
                        )
                        if sent is None:
                            return []
                        updated_ids.append(sent.id)
                else:
                    if self._room_delivery_current(key, version) and len(chunks) < len(ids):
                        failed = await self._delete_room_webhook_messages(
                            webhook, key[0], destination_channel_id, ids[len(chunks):],
                        )
                        if failed:
                            channel = self.bot.get_channel(destination_channel_id) or await self.bot.fetch_channel(destination_channel_id)
                            failed = await self._delete_room_channel_messages(channel, key[0], destination_channel_id, failed)
                        updated_ids = updated_ids[:len(chunks)] + failed
                        if failed:
                            return []  # Incomplete edit; keep mappings and let recovery retry.
            finally:
                # Keep newly created parts discoverable even if an edit/delete arrives mid-request.
                if updated_ids != ids:
                    await self.bot.store.replace_bridge_message_links(
                        *key, destination_channel_id, updated_ids,
                    )
            if missing_id is None:
                if not self.bot.guild_access_allowed(key[0]) or not self._room_delivery_current(key, version):
                    return []
                return updated_ids
        # The channel API, not the webhook API, confirmed actual message deletion.
        # Release the group lock before cascading to the original.
        await self._delete_room_group(key, trigger_id=missing_id, delete_origin=True)
        return []

    async def _after_room_copy_delivery(
        self, message: discord.Message, destination_channel_id: int, sent_ids: list[int],
        reply_preview: ReplyPreview | None, *, translated: bool, version: int | None,
        room_id: int, language: str,
    ) -> None:
        key = (message.guild.id, message.channel.id, message.id)
        # A destination can be deleted before the send response is mapped.
        early_delete = next(
            (sent_id for sent_id in sent_ids
             if self._room_deleted.get((key[0], destination_channel_id, sent_id))),
            None,
        )
        if early_delete is not None:
            await self._delete_room_group(key, trigger_id=early_delete, delete_origin=True)
            return
        if not sent_ids or not self._room_delivery_current(key, version):
            return
        if reply_preview is not None:
            self._spawn(
                self._refresh_room_reply_preview(
                    message, destination_channel_id, sent_ids[0], reply_preview, version=version,
                    room_id=room_id, language=language,
                )
            )
        if translated:
            await self.bot.store.record_usage(message.guild.id, len(message.content or ""))

    async def _send_room_copy(
        self,
        message: discord.Message,
        room: TranslationRoom,
        destination_member: TranslationRoomChannel,
        *,
        source_language: str = "auto",
        context: tuple[str, ...] = (),
        retry_stale_webhook: bool = True,
        force_attachment_links: bool = False,
    ) -> None:
        if destination_member.channel_id == message.channel.id:
            return
        destination = self.bot.get_channel(destination_member.channel_id)
        if destination is None:
            destination = await self.bot.fetch_channel(destination_member.channel_id)
        if not hasattr(destination, "create_webhook"):
            log.warning("Translation-room destination %s cannot host a webhook", destination_member.channel_id)
            return

        if not await self._room_route_active(
            (message.guild.id, message.channel.id, message.id),
            destination_member.channel_id, destination_member.room_id, destination_member.language,
        ):
            return
        rendered, translated = await self._translated_room_content(
            message,
            destination_member.language,
            source_language,
            context=context,
        )
        reply_preview = await self._room_reply_preview(
                message, destination_member.channel_id, destination_member.room_id, destination_member.language,
            )
        body = rendered

        if force_attachment_links:
            files = []
            fallback_attachment_lines = [
                attachment_fallback(attachment.filename, attachment.url, spoiler=attachment.is_spoiler()) for attachment in message.attachments
            ]
        else:
            files, fallback_attachment_lines = await self._attachment_files(message)
        if fallback_attachment_lines:
            suffix = "\n".join(fallback_attachment_lines)
            body = f"{body}\n{suffix}".strip() if body else suffix

        sticker_lines = []
        for sticker in message.stickers:
            url = getattr(sticker, "url", None)
            sticker_lines.append(str(url) if url else f"[Sticker: {sticker.name}]")
        if sticker_lines:
            suffix = "\n".join(sticker_lines)
            body = f"{body}\n{suffix}".strip() if body else suffix

        chunks = room_chunks(body, reply_preview, BRIDGE_CONTENT_LIMIT)
        webhook = await self.bot.bridge_webhooks.ensure(destination)
        username = (getattr(message.author, "display_name", None) or message.author.name or "Discord user")[:80]
        avatar = getattr(getattr(message.author, "display_avatar", None), "url", None)

        sent_ids: list[int] = []
        try:
            for index, piece in enumerate(chunks):
                kwargs = {
                    "content": piece or None,
                    "username": username,
                    "avatar_url": str(avatar) if avatar else None,
                    "allowed_mentions": discord.AllowedMentions.none(),
                    "wait": True,
                }
                if index == 0:
                    if files:
                        kwargs["files"] = files
                if not self.bot.guild_access_allowed(message.guild.id):
                    return
                sent = await webhook.send(**kwargs)
                if sent is not None:
                    sent_ids.append(sent.id)
        except discord.NotFound:
            if retry_stale_webhook:
                await self.bot.bridge_webhooks.invalidate(message.guild.id, destination_member.channel_id)
                await self._send_room_copy(
                    message,
                    room,
                    destination_member,
                    source_language=source_language,
                    context=context,
                    retry_stale_webhook=False,
                    force_attachment_links=force_attachment_links,
                )
                return
            raise
        except discord.HTTPException as exc:
            # A file can occasionally fail to upload even though the message itself
            # is valid (CDN/size/transient upload issue). If the first webhook send
            # failed while carrying files, retry once with durable source URLs so an
            # image/file-only message is never silently lost from the translated room.
            if files and not sent_ids and not force_attachment_links:
                log.warning(
                    "Attachment upload failed for room message %s -> %s; retrying with attachment links: %s",
                    message.id,
                    destination_member.channel_id,
                    exc,
                )
                for item in files:
                    try:
                        item.close()
                    except Exception:
                        pass
                await self._send_room_copy(
                    message,
                    room,
                    destination_member,
                    source_language=source_language,
                    context=context,
                    retry_stale_webhook=retry_stale_webhook,
                    force_attachment_links=True,
                )
                return
            raise

        await self.bot.store.replace_bridge_message_links(
            message.guild.id,
            message.channel.id,
            message.id,
            destination_member.channel_id,
            sent_ids,
        )
        if reply_preview is not None and sent_ids:
            self._spawn(
                self._refresh_room_reply_preview(
                    message, destination_member.channel_id, sent_ids[0], reply_preview,
                    room_id=destination_member.room_id, language=destination_member.language,
                )
            )
        if translated:
            await self.bot.store.record_usage(message.guild.id, len(message.content or ""))

    async def _translated_room_content(
        self,
        message: discord.Message,
        target_language: str,
        source_language: str,
        *,
        context: tuple[str, ...] = (),
    ) -> tuple[str, bool]:
        content = message.content or ""
        if not content:
            return "", False
        if not is_translatable_message(content, self.bot.settings.passive_min_chars):
            return content, False

        try:
            # Source language was resolved once for the whole room message using
            # detection + script clues + conservative confidence + channel fallback.
            result = await self.bot.engine.translate(
                content, target_language, source_language, context=context
            )
            return result.translated, result.source != result.target
        except TranslationError as exc:
            await self.bot.store.record_usage(message.guild.id, len(content), error=True)
            log.warning(
                "Could not translate room message %s from %s into %s; mirroring original text with media: %s",
                message.id,
                source_language,
                target_language,
                exc,
            )
            return f"⚠️ Translation unavailable\n{content}", False

    async def _attachment_files(self, message: discord.Message) -> tuple[list[discord.File], list[str]]:
        files: list[discord.File] = []
        fallback_lines: list[str] = []
        for attachment in message.attachments:
            try:
                files.append(
                    await attachment.to_file(
                        use_cached=True,
                        spoiler=attachment.is_spoiler(),
                    )
                )
            except (discord.HTTPException, discord.NotFound, discord.Forbidden, OSError) as exc:
                log.debug("Could not re-upload attachment %s: %s", attachment.id, exc)
                fallback_lines.append(attachment_fallback(attachment.filename, attachment.url, spoiler=attachment.is_spoiler()))
        return files, fallback_lines

    async def _translated_reply_url(
        self, message: discord.Message, destination_channel_id: int,
        room_id: int, language: str,
    ) -> str | None:
        reference = message.reference
        if reference is None or reference.message_id is None or message.guild is None:
            return None
        if (reference.channel_id or message.channel.id) != message.channel.id:
            return None
        if getattr(reference, "guild_id", None) not in (None, message.guild.id):
            return None

        referenced_id = int(reference.message_id)
        reverse = await self.bot.store.get_bridge_origin_for_translated(message.guild.id, referenced_id)
        if reverse is not None:
            if reverse.destination_channel_id != message.channel.id:
                return None
            origin_channel_id = reverse.origin_channel_id
            origin_message_id = reverse.origin_message_id
        else:
            origin_channel_id = message.channel.id
            origin_message_id = referenced_id

        # The parent must still belong to this room, not merely have an old
        # bridge mapping from a previous channel configuration.
        route_source = message.channel.id if origin_channel_id == destination_channel_id else origin_channel_id
        if not await self.bot.store.room_route_active(
            message.guild.id, route_source, destination_channel_id, room_id, language,
        ):
            return None
        if destination_channel_id == origin_channel_id:
            destination_message_id = origin_message_id
        else:
            links = await self.bot.store.get_bridge_message_links_for_destination(
                message.guild.id, origin_channel_id, origin_message_id, destination_channel_id,
            )
            if not links:
                return None
            destination_message_id = min(links, key=lambda link: link.part_index).translated_message_id

        return (
            f"https://discord.com/channels/{message.guild.id}/"
            f"{destination_channel_id}/{destination_message_id}"
        )

    async def _room_reply_preview(
        self, message: discord.Message, destination_channel_id: int,
        room_id: int, language: str,
    ) -> ReplyPreview | None:
        reference = message.reference
        if reference is None or reference.message_id is None or message.guild is None:
            return None
        if (reference.channel_id or message.channel.id) != message.channel.id:
            return None
        if getattr(reference, "guild_id", None) not in (None, message.guild.id):
            return None

        parent = reference.resolved if isinstance(reference.resolved, discord.Message) else None
        author_name = room_author_name(parent) if parent is not None else "…"
        target_url = await self._translated_reply_url(message, destination_channel_id, room_id, language)
        if target_url is not None:
            try:
                destination = self.bot.get_channel(destination_channel_id)
                if destination is None:
                    destination = await self.bot.fetch_channel(destination_channel_id)
                preview_message = await destination.fetch_message(int(target_url.rsplit("/", 1)[1]))
                preview_text = room_message_text(preview_message)
                return ReplyPreview(
                    room_author_name(preview_message), target_url,
                    reply_excerpt(preview_text) if preview_text.strip() else "📎",
                )
            except (discord.NotFound, discord.Forbidden, discord.HTTPException, AttributeError):
                pass
        # Never copy a foreign-language excerpt or a source-channel jump URL.
        # The compact neutral header can be upgraded once the local copy exists.
        return ReplyPreview(author_name, None, "…")

    async def _refresh_room_reply_preview(
        self,
        message: discord.Message,
        destination_channel_id: int,
        copy_id: int,
        initial_preview: ReplyPreview,
        *,
        version: int | None = None,
        room_id: int | None = None,
        language: str | None = None,
    ) -> None:
        version_key = (message.guild.id, message.channel.id, message.id)
        if version is None:
            version = self._room_versions.get(version_key)
        last_preview = initial_preview
        for delay in (0.6, 1.4, 3.0):
            await asyncio.sleep(delay)
            if not self._room_delivery_current(version_key, version):
                return
            links = await self.bot.store.get_bridge_message_links_for_destination(
                message.guild.id, message.channel.id, message.id, destination_channel_id
            )
            if not any(link.translated_message_id == copy_id for link in links):
                return
            preview = await self._room_reply_preview(message, destination_channel_id, room_id, language)
            if preview is None or preview.url is None or preview == last_preview:
                continue
            try:
                destination = self.bot.get_channel(destination_channel_id)
                if destination is None:
                    destination = await self.bot.fetch_channel(destination_channel_id)
                webhook = await self.bot.bridge_webhooks.ensure(destination)
                async with self._room_group_lock(version_key):
                    if not self._room_delivery_current(version_key, version):
                        return
                    current_message = await webhook.fetch_message(copy_id)
                    if not current_message.content:
                        return
                    # Preserve any newer translation and automatic URL/media previews.
                    current_body = room_body(current_message.content)
                    updated_content = room_description(current_body, preview)
                    if not self._room_delivery_current(version_key, version):
                        return
                    if updated_content != current_message.content and len(updated_content) <= 2000:
                        if not await self._room_route_active(version_key, destination_channel_id, room_id, language):
                            return
                        if not self._room_delivery_current(version_key, version):
                            return
                        await webhook.edit_message(
                            copy_id, content=updated_content, allowed_mentions=discord.AllowedMentions.none()
                        )
                    last_preview = preview
            except (discord.NotFound, discord.Forbidden, discord.HTTPException, AttributeError) as exc:
                log.debug("Could not refresh room reply preview for %s: %s", copy_id, exc)
                return

    @commands.Cog.listener()
    async def on_raw_message_edit(self, payload: discord.RawMessageUpdateEvent) -> None:
        if payload.guild_id is None or not self.bot.guild_access_allowed(payload.guild_id):
            return
        if "content" not in payload.data and "attachments" not in payload.data:
            flags = payload.data.get("flags")
            if not isinstance(flags, int):
                return
            previous = getattr(getattr(payload, "cached_message", None), "flags", None)
            if previous is not None and previous.suppress_embeds == bool(flags & 4):
                return
            if previous is None and "embeds" in payload.data:
                return  # Ordinary unfurl events are not author edits.
        # Webhook copies are derived views, not independent author inputs.
        # Even an external token-holder edit must never rewrite a human's original
        # or be retranslated into the other rooms.
        if payload.data.get("webhook_id"):
            return
        key = (payload.guild_id, payload.channel_id, payload.message_id)
        if self._room_deleted.get(key):
            return
        if key not in self._room_versions:
            room = await self.bot.store.get_translation_room_for_channel(*key[:2])
            if room is None or not room.enabled or self._room_deleted.get(key):
                return
            reverse = await self.bot.store.get_bridge_origin_for_translated(key[0], key[2])
            if reverse is not None:
                return
        if self._room_deleted.get(key):
            return
        version = self._room_versions.get(key, 0) + 1
        self._room_versions[key] = version
        async with self._room_group_lock(key):
            if not self._room_delivery_current(key, version):
                return
            if not await self.bot.store.mark_pending_room_edit(*key):
                return
        # Lifecycle work must not be dropped when the passive translation queue is full.
        await self._refresh_room_message(*key, version=version)

    async def _refresh_room_message(self, guild_id: int, channel_id: int, message_id: int, *, version: int) -> None:
        key = (guild_id, channel_id, message_id)
        try:
            room = await self.bot.store.get_translation_room_for_channel(guild_id, channel_id)
            if not self._room_delivery_current(key, version):
                return
            if room is None:
                await self._discard_room_edit(key, version)
                return
            if not room.enabled:
                return
            if not (await self.bot.store.get_guild(guild_id)).enabled:
                return
            if await self.bot.store.has_pending_room_deletion(*key):
                return
            channel = self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
            if not hasattr(channel, "fetch_message"):
                return
            message = await channel.fetch_message(message_id)
            if message.webhook_id is not None or message.author.bot:
                await self._discard_room_edit(key, version)
                return
            user_settings = await self.bot.store.get_user(message.author.id)
            if user_settings.opt_out:
                await self._discard_room_edit(key, version)
                return
            if not self._room_delivery_current(key, version):
                return
            members = await self.bot.store.list_translation_room_channels(room.room_id)
            terminal = await self.bot.store.terminal_room_destinations(key)
            queued = await self.bot.store.has_room_deliveries(key)
            links = await self.bot.store.get_bridge_message_links(*key)
            mapped = {link.destination_channel_id for link in links}
            # An edit is not a new message. Never introduce historical content into
            # newly linked channels or recreate a cancelled initial delivery.
            members = [
                member for member in members if member.channel_id == channel_id
                or (member.channel_id in mapped and member.channel_id not in terminal
                    and not await self.bot.store.has_room_deliveries(key, member.channel_id))
            ]
            if not await self.bot.store.pending_room_edit_scope_matches(*key):
                # A room was reconfigured since this edit was recorded. Do not
                # replay historical text into newly linked or reassigned channels.
                await self._discard_room_edit(key, version)
                return
            delivered = await self._broadcast_room_message(
                message, room, members, version=version, replace_existing=True,
            )
            if delivered and not queued:
                await self._discard_room_edit(key, version)
        except discord.NotFound as exc:
            if getattr(exc, "code", None) == 10008:
                await self._handle_room_delete(*key)
            else:
                log.warning("Could not resolve original for pending edit %s: %s", key, exc)
        except Exception:
            log.exception("Failed to refresh translation-room edit for message %s", message_id)

    async def _discard_room_edit(self, key: tuple[int, int, int], version: int) -> None:
        async with self._room_group_lock(key):
            if self._room_delivery_current(key, version):
                await self.bot.store.finish_pending_room_edit(*key)

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent) -> None:
        if payload.guild_id is not None:
            await self._handle_room_delete(payload.guild_id, payload.channel_id, payload.message_id)

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent) -> None:
        if payload.guild_id is not None:
            await self._delete_bulk_room_copies(payload.guild_id, payload.channel_id, payload.message_ids)

    async def _delete_bulk_room_copies(self, guild_id: int, channel_id: int, message_ids) -> None:
        for message_id in message_ids:
            await self._handle_room_delete(guild_id, channel_id, int(message_id))

    async def _handle_room_delete(self, guild_id: int, channel_id: int, message_id: int) -> None:
        key = (guild_id, channel_id, message_id)
        if self._room_internal_deletes.get(key) or self._room_deleted.get(key):
            return
        self._room_deleted.set(key, True)
        self._room_versions.pop(key, None)
        reverse = await self.bot.store.get_bridge_origin_for_translated(guild_id, message_id)
        if reverse is None:
            await self._delete_room_group(key, trigger_id=message_id, delete_origin=False, marked=True)
        else:
            origin = (guild_id, reverse.origin_channel_id, reverse.origin_message_id)
            await self._delete_room_group(origin, trigger_id=message_id, delete_origin=True)

    async def _delete_room_group(
        self, key: tuple[int, int, int], *, trigger_id: int | None, delete_origin: bool, marked: bool = False,
    ) -> None:
        if not marked and self._room_deleted.get(key):
            return
        self._room_deleted.set(key, True)
        self._room_versions.pop(key, None)
        async with self._room_group_lock(key):
            unresolved_delivery = await self.bot.store.cancel_pending_room_deliveries(key)
            links = await self.bot.store.get_bridge_message_links(*key)
            if not links and not delete_origin and not unresolved_delivery and not await self.bot.store.has_pending_room_deletion(*key):
                await self.bot.store.finish_pending_room_edit(*key)
                return
            # Persist the deletion intent before Discord requests. Keep mappings until
            # every member has been deleted or confirmed absent, even across restarts.
            await self.bot.store.mark_pending_room_deletion(*key, delete_origin)
            copies_deleted = await self._delete_mapped_room_copies(key[0], links, exclude_id=trigger_id)
            origin_deleted = True
            if delete_origin:
                guild_id, channel_id, message_id = key
                try:
                    channel = self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
                    await channel.get_partial_message(message_id).delete()
                except discord.NotFound:
                    pass
                except (discord.Forbidden, discord.HTTPException, AttributeError) as exc:
                    origin_deleted = False
                    log.warning("Could not delete linked original %s in channel %s (Manage Messages required): %s",
                                message_id, channel_id, exc)
            if copies_deleted and origin_deleted and not await self.bot.store.has_room_deliveries(key):
                await self.bot.store.finish_pending_room_deletion(*key)
            else:
                log.warning("Room deletion remains pending for %s; automatic recovery will retry", key)

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        await self._recover_room_lifecycle()

    @commands.Cog.listener()
    async def on_resumed(self) -> None:
        await self._recover_room_lifecycle()

    async def _room_lifecycle_loop(self) -> None:
        await self.bot.wait_until_ready()
        while not self.bot.is_closed():
            await asyncio.sleep(30)
            if not self.bot.is_ready():
                continue
            try:
                await self._recover_room_lifecycle()
            except Exception:
                log.exception("Periodic room lifecycle recovery failed")

    async def _recover_room_lifecycle(self) -> None:
        async with self._room_recovery_lock:
            await self._reconcile_room_deliveries()
            await self._retry_pending_room_deletions()
            await self._retry_pending_room_edits()

    async def _reconcile_room_deliveries(self) -> None:
        completed, retired = await self.bot.store.reconcile_room_deliveries(time.time())
        if completed or retired:
            log.info("Automatic room delivery recovery: %s completed, %s retired without resend", completed, retired)
            self._room_dispatch_wake.set()

    async def _retry_pending_room_edits(self) -> None:
        for key in await self.bot.store.list_pending_room_edits():
            if self.bot.get_guild(key[0]) is None or not self.bot.guild_access_allowed(key[0]):
                continue
            if key in self._room_dispatch_jobs or await self.bot.store.has_room_deliveries(key):
                continue
            async with self._room_group_lock(key):
                if self._room_deleted.get(key) or not await self.bot.store.has_pending_room_edit(*key):
                    continue
                if key in self._room_dispatch_jobs or await self.bot.store.has_room_deliveries(key):
                    continue
                version = self._room_versions.get(key, 0) + 1
                self._room_versions[key] = version
            await self._refresh_room_message(*key, version=version)

    async def _retry_pending_room_deletions(self) -> None:
        for guild_id, channel_id, message_id, delete_origin in await self.bot.store.list_pending_room_deletions():
            if self.bot.get_guild(guild_id) is None:
                continue
            await self._delete_room_group(
                (guild_id, channel_id, message_id), trigger_id=None, delete_origin=delete_origin, marked=True,
            )

    async def _delete_room_webhook_messages(self, webhook, guild_id: int, channel_id: int, message_ids) -> list[int]:
        failed = []
        for message_id in message_ids:
            key = (guild_id, channel_id, message_id)
            self._room_internal_deletes.set(key, True)
            try:
                await webhook.delete_message(message_id)
            except discord.NotFound:
                # An unknown message on a replacement webhook does not prove
                # the channel message is absent. Let channel deletion verify it.
                self._room_internal_deletes.pop(key)
                failed.append(message_id)
            except (discord.Forbidden, discord.HTTPException) as exc:
                self._room_internal_deletes.pop(key)
                failed.append(message_id)
                log.warning("Could not delete room copy %s: %s", message_id, exc)
        return failed

    async def _delete_room_channel_messages(self, channel, guild_id: int, channel_id: int, message_ids) -> list[int]:
        failed = []
        for message_id in message_ids:
            key = (guild_id, channel_id, message_id)
            self._room_internal_deletes.set(key, True)
            try:
                await channel.get_partial_message(message_id).delete()
            except discord.NotFound as exc:
                if getattr(exc, "code", None) != 10008:
                    self._room_internal_deletes.pop(key)
                    failed.append(message_id)
            except (discord.Forbidden, discord.HTTPException, AttributeError) as exc:
                self._room_internal_deletes.pop(key)
                failed.append(message_id)
                log.warning("Could not delete linked copy %s in channel %s: %s", message_id, channel_id, exc)
        return failed

    async def _delete_mapped_room_copies(self, guild_id: int, links, *, exclude_id: int | None = None) -> bool:
        grouped: dict[int, list[int]] = defaultdict(list)
        for link in links:
            if link.translated_message_id != exclude_id:
                grouped[link.destination_channel_id].append(link.translated_message_id)

        complete = True
        for destination_channel_id, translated_ids in grouped.items():
            try:
                channel = self.bot.get_channel(destination_channel_id) or await self.bot.fetch_channel(
                    destination_channel_id
                )
            except discord.NotFound:
                continue  # The destination channel itself is gone.
            except (discord.Forbidden, discord.HTTPException) as exc:
                log.warning("Could not access room channel %s: %s", destination_channel_id, exc)
                complete = False
                continue
            try:
                webhook = await self.bot.bridge_webhooks.ensure(channel)
                failed = await self._delete_room_webhook_messages(webhook, guild_id, destination_channel_id, translated_ids)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException, RuntimeError) as exc:
                log.warning("Could not access room webhook in channel %s: %s", destination_channel_id, exc)
                failed = translated_ids
            # A deleted or inaccessible webhook may leave its messages behind. The bot
            # can still delete them through the channel with Manage Messages.
            if await self._delete_room_channel_messages(channel, guild_id, destination_channel_id, failed):
                complete = False
        return complete

    async def _delete_all_room_copies(
        self,
        guild_id: int,
        origin_channel_id: int,
        origin_message_id: int,
        *,
        delete_links: bool,
        exclude_id: int | None = None,
    ) -> None:
        key = (guild_id, origin_channel_id, origin_message_id)
        async with self._room_group_lock(key):
            links = await self.bot.store.get_bridge_message_links(*key)
            if await self._delete_mapped_room_copies(guild_id, links, exclude_id=exclude_id):
                if delete_links and links:
                    await self.bot.store.delete_bridge_message_links(*key)

    # -------------------------------------------------------------------------
    # Legacy same-channel passive translation
    # -------------------------------------------------------------------------

    async def _process_passive(self, message: discord.Message, rule) -> None:
        if not self.bot.guild_access_allowed(message.guild.id):
            return
        try:
            source = rule.source_language or await self.bot.engine.detect_language(message.content)
            for target in rule.target_languages:
                if not self.bot.guild_access_allowed(message.guild.id):
                    return
                if target == source:
                    continue
                result = await self.bot.engine.translate(message.content, target, source)
                result.translated = await self.bot.app_emojis.rewrite(result.translated)
                embeds = translation_embeds(result, title_prefix=f"{message.author.display_name}")
                for embed in embeds:
                    if not self.bot.guild_access_allowed(message.guild.id):
                        return
                    if rule.reply_mode == "reply":
                        await message.reply(
                            embed=embed,
                            mention_author=False,
                            allowed_mentions=discord.AllowedMentions.none(),
                        )
                    else:
                        await message.channel.send(
                            embed=embed,
                            allowed_mentions=discord.AllowedMentions.none(),
                        )
                await self.bot.store.record_usage(message.guild.id, len(message.content))
        except TranslationError as exc:
            await self.bot.store.record_usage(message.guild.id, len(message.content), error=True)
            log.warning("Passive translation failed for message %s: %s", message.id, exc)
        except discord.HTTPException as exc:
            log.warning("Discord send failed for passive translation of %s: %s", message.id, exc)
        except Exception:
            log.exception("Unexpected passive translation error for message %s", message.id)

    # -------------------------------------------------------------------------
    # Translation-room reaction bridge
    # -------------------------------------------------------------------------

    async def _resolve_room_reaction_origin(self, payload: discord.RawReactionActionEvent):
        """Resolve an original human message and its translated copies.

        A reaction can originate on the human-authored message or on any webhook
        translation. If it lands on the original before Qwen has finished creating
        copies, briefly wait for bridge-message links so fast reactions are not lost.
        """
        reverse = await self.bot.store.get_bridge_origin_for_translated(payload.guild_id, payload.message_id)
        if reverse is not None:
            if reverse.destination_channel_id != payload.channel_id:
                return None
            links = await self.bot.store.get_bridge_message_links(
                payload.guild_id, reverse.origin_channel_id, reverse.origin_message_id
            )
            return reverse.origin_channel_id, reverse.origin_message_id, reverse.part_index, links

        room = await self.bot.store.get_translation_room_for_channel(payload.guild_id, payload.channel_id)
        if room is None or not room.enabled:
            return None

        links = await self.bot.store.get_bridge_message_links(
            payload.guild_id, payload.channel_id, payload.message_id
        )
        if not links:
            # Reactions can arrive before a slower Qwen fan-out has created the
            # bridge links. Only wait for human-authored room messages; reactions
            # on unrelated bot/webhook posts should be ignored immediately.
            source_message = await self._fetch_room_reaction_message(payload.channel_id, payload.message_id)
            if source_message is None or source_message.webhook_id is not None or source_message.author.bot:
                return None
            for attempt in range(20):
                links = await self.bot.store.get_bridge_message_links(
                    payload.guild_id, payload.channel_id, payload.message_id
                )
                if links:
                    break
                if attempt < 19:
                    await asyncio.sleep(0.5)
        if not links:
            return None
        return payload.channel_id, payload.message_id, 0, links

    @staticmethod
    def _reaction_targets(origin_channel_id: int, origin_message_id: int, part_index: int, links):
        """Choose the equivalent message part in every language channel."""
        targets: dict[int, int] = {origin_channel_id: origin_message_id}
        grouped: dict[int, list] = defaultdict(list)
        for link in links:
            grouped[link.destination_channel_id].append(link)
        for channel_id, channel_links in grouped.items():
            channel_links.sort(key=lambda value: value.part_index)
            chosen = next((value for value in channel_links if value.part_index == part_index), channel_links[0])
            targets[channel_id] = chosen.translated_message_id
        return tuple(targets.items())

    async def _fetch_room_reaction_message(self, channel_id: int, message_id: int):
        try:
            channel = self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
            if not hasattr(channel, "fetch_message"):
                return None
            return await channel.fetch_message(message_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return None

    def _reaction_state(self, message: discord.Message, reaction_key: str) -> tuple[int, bool]:
        """Return (human_count, bot_has_reaction) for one canonical reaction."""
        for reaction in message.reactions:
            if self.bot.app_emojis.reaction_key(reaction.emoji) != reaction_key:
                continue
            bot_has = bool(getattr(reaction, "me", False))
            count = int(getattr(reaction, "count", 0) or 0)
            return max(0, count - (1 if bot_has else 0)), bot_has
        return 0, False

    async def _sync_room_reaction(self, payload: discord.RawReactionActionEvent) -> None:
        resolved = await self._resolve_room_reaction_origin(payload)
        if resolved is None:
            return
        origin_channel_id, origin_message_id, part_index, links = resolved
        reaction_key = self.bot.app_emojis.reaction_key(payload.emoji)
        lock_key = (payload.guild_id, origin_message_id, reaction_key)
        lock = self._reaction_locks.setdefault(lock_key, asyncio.Lock())
        key = (payload.guild_id, origin_channel_id, origin_message_id)

        async with lock:
            if self._room_deleted.get(key) or not self.bot.guild_access_allowed(payload.guild_id):
                return
            # Reload after acquiring the lock: edits may have changed the mapped parts.
            links = await self.bot.store.get_bridge_message_links(*key)
            if not links:
                return
            room = await self.bot.store.get_translation_room_for_channel(payload.guild_id, origin_channel_id)
            if room is None or not room.enabled:
                return
            members = await self.bot.store.list_translation_room_channels(room.room_id)
            languages = {member.channel_id: member.language for member in members if member.enabled}

            async def active_destination(channel_id: int) -> bool:
                return channel_id in languages and await self._room_route_active(
                    key, channel_id, room.room_id, languages[channel_id],
                )

            if payload.channel_id != origin_channel_id and not await active_destination(payload.channel_id):
                return
            targets = self._reaction_targets(origin_channel_id, origin_message_id, part_index, links)
            targets = [
                (channel_id, message_id) for channel_id, message_id in targets
                if channel_id == origin_channel_id or await active_destination(channel_id)
            ]
            if len(targets) < 2:
                return
            fetched = await asyncio.gather(
                *(self._fetch_room_reaction_message(channel_id, message_id) for channel_id, message_id in targets)
            )
            messages = [message for message in fetched if message is not None]
            if len(messages) < 2:
                return
            complete = len(messages) == len(targets)

            states = [(message, *self._reaction_state(message, reaction_key)) for message in messages]
            any_human_reaction = any(human_count > 0 for _, human_count, _ in states)
            reaction_token = await self.bot.app_emojis.reaction_token(payload.emoji)
            bot_user = self.bot.user
            if bot_user is None or self._room_deleted.get(key) or not self.bot.guild_access_allowed(payload.guild_id):
                return

            # Recheck membership after fetching messages and resolving the emoji.
            # Do not use a stale remote reaction as evidence in a different room.
            if payload.channel_id != origin_channel_id and not await active_destination(payload.channel_id):
                return
            for channel_id, _ in targets:
                if channel_id != origin_channel_id and not await active_destination(channel_id):
                    return
            if self._room_deleted.get(key) or not self.bot.guild_access_allowed(payload.guild_id):
                return
            jobs = []
            for message, human_count, bot_has in states:
                # A single bot identity cannot reproduce cross-channel per-user
                # counts. Instead it mirrors reaction *presence*: if nobody in this
                # local channel has the reaction but somebody elsewhere does, the
                # bot supplies one mirrored reaction. If a local human reacts too,
                # remove the bot duplicate so the displayed local count stays honest.
                if any_human_reaction and human_count == 0 and not bot_has:
                    jobs.append(message.add_reaction(reaction_token))
                elif bot_has and (human_count > 0 or (complete and not any_human_reaction)):
                    jobs.append(message.remove_reaction(reaction_token, bot_user))

            if jobs:
                results = await asyncio.gather(*jobs, return_exceptions=True)
                for result in results:
                    if isinstance(result, (discord.Forbidden, discord.NotFound, discord.HTTPException)):
                        log.debug("Could not synchronize a translation-room reaction: %s", result)
                    elif isinstance(result, Exception):
                        log.warning("Unexpected translation-room reaction sync failure: %s", result)

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent) -> None:
        if not self.bot.guild_access_allowed(payload.guild_id):
            return
        if payload.guild_id is None or payload.user_id == getattr(self.bot.user, "id", None):
            return
        if self.bot.settings.enable_room_reaction_bridge:
            self._spawn(self._sync_room_reaction(payload))

    # -------------------------------------------------------------------------
    # Flag reaction translation
    # -------------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent) -> None:
        if not self.bot.guild_access_allowed(payload.guild_id):
            return
        if payload.user_id == getattr(self.bot.user, "id", None) or payload.guild_id is None:
            return
        if self.bot.settings.enable_room_reaction_bridge:
            self._spawn(self._sync_room_reaction(payload))
        if not self.bot.settings.enable_reaction_translation:
            return
        target = FLAG_TO_LANGUAGE.get(str(payload.emoji))
        if not target:
            return

        key = (payload.message_id, target)
        if self._reaction_seen.get(key):
            return
        self._reaction_seen.set(key, True)

        guild_settings = await self.bot.store.get_guild(payload.guild_id)
        if not guild_settings.enabled or not guild_settings.reaction_enabled:
            return
        self._spawn(self._process_reaction(payload, target))

    async def _process_reaction(self, payload: discord.RawReactionActionEvent, target: str) -> None:
        if not self.bot.guild_access_allowed(payload.guild_id):
            return
        try:
            channel = self.bot.get_channel(payload.channel_id) or await self.bot.fetch_channel(payload.channel_id)
            if not hasattr(channel, "fetch_message"):
                return
            message = await channel.fetch_message(payload.message_id)
            if message.webhook_id is not None:
                return
            if not message.content or message.author.id == self.bot.user.id:
                return
            if len(message.content) > self.bot.settings.max_translation_chars:
                return
            if not is_translatable_message(message.content, self.bot.settings.passive_min_chars):
                return
            author_settings = await self.bot.store.get_user(message.author.id)
            if author_settings.opt_out:
                return
            await self.bot.app_emojis.prewarm(message.content)
            if not self.bot.guild_access_allowed(payload.guild_id):
                return
            result = await self.bot.engine.translate(message.content, target, "auto")
            result.translated = await self.bot.app_emojis.rewrite(result.translated)
            embeds = translation_embeds(result, title_prefix=f"Flag translation • {message.author.display_name}")
            for embed in embeds:
                if not self.bot.guild_access_allowed(payload.guild_id):
                    return
                await message.reply(
                    embed=embed,
                    mention_author=False,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            await self.bot.store.record_usage(payload.guild_id, len(message.content))
        except discord.Forbidden:
            log.debug(
                "Could not post reaction translation in channel %s for message %s",
                payload.channel_id,
                payload.message_id,
            )
        except TranslationError as exc:
            await self.bot.store.record_usage(payload.guild_id, 0, error=True)
            log.debug("Reaction translation failed: %s", exc)
        except Exception:
            log.exception("Unexpected reaction translation error")


async def setup(bot) -> None:
    await bot.add_cog(ListenerCog(bot))
