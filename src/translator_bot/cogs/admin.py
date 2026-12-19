from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass

import discord
from discord import app_commands
from discord.ext import commands

from ..db import ChannelRule, GuildSettings, room_setup_snapshot
from ..room_access import (
    guild_setup_lock, _overwrite_signature, _permission_signature,
    _validate_self_service_scope, _fresh_setup_channels, _visibility_overwrites,
)
from ..discord_utils import language_autocomplete, parse_targets, source_language_autocomplete
from ..languages import (
    LANGUAGES,
    MIRROR_COMMON_LANGUAGE_CODES,
    language_name,
    mirror_language_pages,
    normalize_language,
    supported_language,
)

log = logging.getLogger(__name__)


def _member_can_manage_guild(interaction: discord.Interaction) -> bool:
    member = interaction.user
    return bool(
        interaction.guild is not None
        and isinstance(member, discord.Member)
        and (member.guild_permissions.manage_guild or member.guild_permissions.administrator)
    )


async def _fresh_admin(bot, interaction):
    guild_id = interaction.guild_id
    if (not _member_can_manage_guild(interaction) or guild_id != interaction.guild.id):
        raise ValueError("You need Manage Server to configure translation rooms.")
    if not bot.guild_access_allowed(guild_id):
        raise ValueError("ToffeeTranslate is unavailable in this server.")
    guild = await bot.fetch_guild(guild_id)
    requester = await guild.fetch_member(interaction.user.id)
    if not (requester.guild_permissions.manage_guild or requester.guild_permissions.administrator):
        raise ValueError("You need Manage Server to configure translation rooms.")
    return guild, requester


@dataclass(frozen=True, slots=True)
class _SetupAccess:
    guild: discord.Guild
    user: discord.Member
    bot_member: discord.Member


async def _fresh_setup_access(bot, interaction):
    guild, requester = await _fresh_admin(bot, interaction)
    return _SetupAccess(guild, requester, await guild.fetch_member(bot.user.id))


def _room_channel_permission_error(bot, guild: discord.Guild, channel, *, member=None) -> str | None:
    if member is None:
        member = guild.me or (guild.get_member(bot.user.id) if bot.user else None)
    if member is None:
        return "I could not resolve my server member permissions."
    if not hasattr(channel, "permissions_for"):
        return "That selection is not a supported server text channel."

    perms = channel.permissions_for(member)
    mention = getattr(channel, "mention", "that channel")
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
    missing = [name for allowed, name in checks if not allowed]
    if missing:
        return f"I need **{', '.join(missing)}** in {mention} for full two-way room mirroring."
    return None


async def _configure_room_link(
    bot,
    interaction: discord.Interaction,
    *,
    source_channel_id: int,
    destination_channel_id: int,
    target_language: str,
    requester_id: int,
) -> str:
    guild = interaction.guild
    if guild is None or interaction.user.id != requester_id or not _member_can_manage_guild(interaction):
        raise ValueError("You need Manage Server to configure translation rooms.")
    if source_channel_id == destination_channel_id:
        raise ValueError("The source and destination channels must be different.")

    async def inspect_channels():
        access = await _fresh_setup_access(bot, interaction)
        current, requester, bot_member = access.guild, access.user, access.bot_member
        channels = await _fresh_setup_channels(current)
        selected = (channels.get(source_channel_id), channels.get(destination_channel_id))
        for channel in selected:
            if not isinstance(channel, discord.TextChannel):
                raise ValueError("A selected text channel no longer exists or is unavailable.")
            if not channel.permissions_for(requester).view_channel:
                raise ValueError("You must be able to view both selected channels.")
            error = _room_channel_permission_error(bot, current, channel, member=bot_member)
            if error:
                raise ValueError(error)
        return selected

    # Serialize legacy link preparation and commit with other room changes and
    # developer suspension. Recheck actual Discord access before persisting.
    async with guild_setup_lock(guild.id):
        try:
            source, destination = await inspect_channels()
            source_room = await bot.store.get_translation_room_for_channel(guild.id, source_channel_id)
            destination_room = await bot.store.get_translation_room_for_channel(guild.id, destination_channel_id)
            if destination_room is not None and (source_room is None or destination_room.room_id != source_room.room_id):
                raise ValueError("The destination channel already belongs to another translation room.")
            if source_room is not None and destination_channel_id == source_room.primary_channel_id:
                raise ValueError("The primary channel cannot be selected as a translated destination.")
            await bot.bridge_webhooks.ensure_with_retry(source)
            await bot.bridge_webhooks.ensure_with_retry(destination)
            await inspect_channels()
            room = await bot.store.link_translation_channel(
                guild.id, source_channel_id, destination_channel_id, target_language, requester_id,
            )
        except (discord.HTTPException, RuntimeError) as exc:
            # HTTP and provider error bodies are not safe customer-facing diagnostics.
            log.warning("Legacy room setup failed for guild %s (%s)", guild.id, type(exc).__name__)
            raise ValueError("Could not prepare the translation room. Review channel permissions and retry.") from exc
    members = await bot.store.list_translation_room_channels(room.room_id)
    destination_member = next((member for member in members if member.channel_id == destination_channel_id), None)
    target = destination_member.language if destination_member else target_language
    return (
        f"✅ Translation room updated. General/primary: <#{room.primary_channel_id}> (**{language_name(room.primary_language)} display + fallback**).\n"
        f"Linked: <#{destination_channel_id}> (**{language_name(target)} display**).\n"
        "Messages, replies, images, GIF links, stickers, and attachments now flow in both directions. "
        "Each message is detected independently; the channel language is only a display target and ambiguity fallback."
    )


class MirrorDestinationSelect(discord.ui.ChannelSelect):
    def __init__(self, parent: "MirrorDestinationView"):
        super().__init__(
            placeholder="Choose the linked language channel…",
            min_values=1,
            max_values=1,
            channel_types=[discord.ChannelType.text, discord.ChannelType.news],
        )
        self.parent_view = parent

    async def callback(self, interaction: discord.Interaction) -> None:
        if not self.values:
            await interaction.response.send_message("Choose a destination channel.", ephemeral=True)
            return
        await self.parent_view.choose_destination(interaction, int(self.values[0].id))


class MirrorDestinationView(discord.ui.View):
    def __init__(
        self,
        bot,
        *,
        requester_id: int,
        guild_id: int,
        source_channel_id: int,
        target_language: str,
    ):
        super().__init__(timeout=180)
        self.bot = bot
        self.requester_id = requester_id
        self.guild_id = guild_id
        self.source_channel_id = source_channel_id
        self.target_language = target_language
        self.add_item(MirrorDestinationSelect(self))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.requester_id:
            await interaction.response.send_message("Only the admin who opened this setup can use it.", ephemeral=True)
            return False
        if not _member_can_manage_guild(interaction):
            await interaction.response.send_message("You need **Manage Server** to configure translation rooms.", ephemeral=True)
            return False
        if (interaction.guild_id != self.guild_id
                or not self.bot.guild_access_allowed(self.guild_id)):
            await interaction.response.send_message("This setup is unavailable in this server.", ephemeral=True)
            return False
        return True

    async def choose_destination(self, interaction: discord.Interaction, destination_channel_id: int) -> None:
        if interaction.guild is None or interaction.guild.id != self.guild_id:
            await interaction.response.send_message("This setup is no longer attached to the original server.", ephemeral=True)
            return
        await interaction.response.defer()
        try:
            result = await _configure_room_link(
                self.bot,
                interaction,
                source_channel_id=self.source_channel_id,
                destination_channel_id=destination_channel_id,
                target_language=self.target_language,
                requester_id=self.requester_id,
            )
        except ValueError as exc:
            await interaction.edit_original_response(content=str(exc), view=None)
            self.stop()
            return
        await interaction.edit_original_response(content=result, view=None)
        self.stop()


class _MirrorPickerBaseView(discord.ui.View):
    def __init__(self, bot, *, requester_id: int, guild_id: int, source_channel_id: int):
        super().__init__(timeout=180)
        self.bot = bot
        self.requester_id = requester_id
        self.guild_id = guild_id
        self.source_channel_id = source_channel_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.requester_id:
            await interaction.response.send_message("Only the admin who opened this setup can use it.", ephemeral=True)
            return False
        if not _member_can_manage_guild(interaction):
            await interaction.response.send_message("You need **Manage Server** to configure translation rooms.", ephemeral=True)
            return False
        if (interaction.guild_id != self.guild_id
                or not self.bot.guild_access_allowed(self.guild_id)):
            await interaction.response.send_message("This setup is unavailable in this server.", ephemeral=True)
            return False
        if interaction.guild is None or interaction.guild.id != self.guild_id:
            await interaction.response.send_message("This setup is no longer attached to the original server.", ephemeral=True)
            return False
        return True

    async def show_destination(self, interaction: discord.Interaction, target_language: str) -> None:
        view = MirrorDestinationView(
            self.bot,
            requester_id=self.requester_id,
            guild_id=self.guild_id,
            source_channel_id=self.source_channel_id,
            target_language=target_language,
        )
        await interaction.response.edit_message(
            content=(
                f"Current channel: <#{self.source_channel_id}>\n"
                f"Linked channel language: **{language_name(target_language)}** (`{target_language}`)\n\n"
                "Choose the channel that should join this translation room. If the current channel is not already "
                "in a room, it becomes the **General/English primary channel**. Users may still type any language there."
            ),
            view=view,
        )
        self.stop()


class MirrorTargetSelect(discord.ui.Select):
    def __init__(self, parent: "MirrorLanguagePickerView"):
        by_code = {lang.code: lang for lang in LANGUAGES}
        options = [
            discord.SelectOption(label=by_code[code].name, value=code, description=f"Channel language: {by_code[code].name}")
            for code in MIRROR_COMMON_LANGUAGE_CODES
        ]
        options.append(
            discord.SelectOption(
                label="More languages…",
                value="__more__",
                description="Browse every other supported language",
            )
        )
        super().__init__(placeholder="Choose the linked channel language…", min_values=1, max_values=1, options=options)
        self.parent_view = parent

    async def callback(self, interaction: discord.Interaction) -> None:
        value = self.values[0]
        if value == "__more__":
            view = MirrorLanguageRangeView(
                self.parent_view.bot,
                requester_id=self.parent_view.requester_id,
                guild_id=self.parent_view.guild_id,
                source_channel_id=self.parent_view.source_channel_id,
            )
            await interaction.response.edit_message(
                content=f"Current channel: <#{self.parent_view.source_channel_id}>\n\nChoose a language range:",
                view=view,
            )
            self.parent_view.stop()
            return
        await self.parent_view.show_destination(interaction, value)


class MirrorLanguagePickerView(_MirrorPickerBaseView):
    def __init__(self, bot, *, requester_id: int, guild_id: int, source_channel_id: int):
        super().__init__(bot, requester_id=requester_id, guild_id=guild_id, source_channel_id=source_channel_id)
        self.add_item(MirrorTargetSelect(self))


class MirrorLanguageRangeSelect(discord.ui.Select):
    def __init__(self, parent: "MirrorLanguageRangeView"):
        self.pages = mirror_language_pages()
        options = []
        for index, page in enumerate(self.pages):
            first, last = page[0], page[-1]
            options.append(
                discord.SelectOption(
                    label=f"{first.name} – {last.name}",
                    value=str(index),
                    description=f"{len(page)} supported language{'s' if len(page) != 1 else ''}",
                )
            )
        super().__init__(placeholder="Choose a language range…", min_values=1, max_values=1, options=options)
        self.parent_view = parent

    async def callback(self, interaction: discord.Interaction) -> None:
        page = self.pages[int(self.values[0])]
        view = MirrorLanguagePageView(
            self.parent_view.bot,
            requester_id=self.parent_view.requester_id,
            guild_id=self.parent_view.guild_id,
            source_channel_id=self.parent_view.source_channel_id,
            languages=page,
        )
        await interaction.response.edit_message(
            content=(
                f"Current channel: <#{self.parent_view.source_channel_id}>\n\n"
                f"Choose the linked channel language (**{page[0].name} – {page[-1].name}**):"
            ),
            view=view,
        )
        self.parent_view.stop()


class MirrorLanguageRangeView(_MirrorPickerBaseView):
    def __init__(self, bot, *, requester_id: int, guild_id: int, source_channel_id: int):
        super().__init__(bot, requester_id=requester_id, guild_id=guild_id, source_channel_id=source_channel_id)
        self.add_item(MirrorLanguageRangeSelect(self))


class MirrorLanguagePageSelect(discord.ui.Select):
    def __init__(self, parent: "MirrorLanguagePageView", languages):
        super().__init__(
            placeholder="Choose the linked channel language…",
            min_values=1,
            max_values=1,
            options=[
                discord.SelectOption(label=lang.name, value=lang.code, description=f"Language code: {lang.code}")
                for lang in languages
            ],
        )
        self.parent_view = parent

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.parent_view.show_destination(interaction, self.values[0])


class MirrorLanguagePageView(_MirrorPickerBaseView):
    def __init__(self, bot, *, requester_id: int, guild_id: int, source_channel_id: int, languages):
        super().__init__(bot, requester_id=requester_id, guild_id=guild_id, source_channel_id=source_channel_id)
        self.add_item(MirrorLanguagePageSelect(self, languages))


def _setup_destinations(primary_id, pairs, *, allow_empty=False):
    destinations = []
    seen = {primary_id}
    for channel, language in pairs:
        if channel is None and language is None:
            continue
        code = supported_language(language) if language else None
        if channel is None or not code:
            raise ValueError("Choose both a destination channel and a valid language for every pair.")
        if channel.id in seen:
            raise ValueError("Choose distinct channels.")
        seen.add(channel.id)
        destinations.append((channel.id, code))
    if not destinations and not allow_empty:
        raise ValueError("Choose at least one destination channel.")
    return destinations


async def _setup_preview(bot, access, primary_id, primary_language, destinations, *, resolved):
    guild = access.guild
    if not bot.guild_access_allowed(guild.id):
        raise ValueError("ToffeeTranslate is unavailable in this server.")
    # Read the current configuration, not the cached routing lookup.
    rooms = await bot.store.list_translation_rooms(guild.id, include_disabled=True)
    selected = {primary_id, *(channel_id for channel_id, _ in destinations)}
    existing = next(((room, members) for room, members in rooms
                     if any(member.channel_id == primary_id for member in members)), None)
    if existing and existing[0].primary_channel_id != primary_id:
        raise ValueError("Choose the existing room's primary channel.")
    for room, members in rooms:
        if (not existing or room.room_id != existing[0].room_id) and any(
            member.channel_id in selected for member in members
        ):
            raise ValueError("A selected channel already belongs to another translation room.")
    if existing and not existing[0].enabled:
        raise ValueError("This room is disabled and cannot be changed through setup.")
    members = existing[1] if existing else []
    if any(member.channel_id == primary_id and not member.enabled for member in members):
        raise ValueError("The primary channel is disabled and cannot be changed through setup.")
    current = {member.channel_id: member.language for member in members if member.enabled}
    proposed = {**current, primary_id: primary_language, **dict(destinations)}
    channels = {}
    for channel_id in proposed:
        channel = resolved.get(channel_id)
        if not isinstance(channel, discord.TextChannel):
            raise ValueError("A selected or existing room channel is no longer available.")
        if not channel.permissions_for(access.user).view_channel:
            raise ValueError("You must be able to view every channel in the resulting room.")
        error = _room_channel_permission_error(bot, guild, channel, member=access.bot_member)
        if error:
            raise ValueError(error)
        channels[channel_id] = channel
    snapshot = room_setup_snapshot(existing[0] if existing else None, members)
    lines = ["**Confirm translation room**", "Messages will be shared between all listed channels.",
             "Check that their audiences are appropriate. Existing channel permissions will not be changed.", ""]
    for channel_id, language in proposed.items():
        label = " (primary)" if channel_id == primary_id else ""
        lines.append(f"<#{channel_id}> — {language_name(language)}{label}")
    preview = "\n".join(lines)
    if len(preview) > 1900:
        raise ValueError("The room is too large to preview safely with this setup command.")
    return snapshot, preview, channels


@dataclass(frozen=True, slots=True)
class SetupChannelCreation:
    name: str
    language: str
    category_id: int | None
    overwrites: tuple
    nsfw: bool
    existing_id: int | None = None
    role_id: int | None = None
    new_overwrites: tuple = ()


def _creation_context(access, primary, channels):
    guild = access.guild
    if not isinstance(primary, discord.TextChannel):
        raise ValueError("The primary channel is no longer available.")
    category = channels.get(primary.category_id) if primary.category_id else None
    if primary.category_id and not isinstance(category, discord.CategoryChannel):
        raise ValueError("The primary category is unavailable.")
    signature = _overwrite_signature(primary)
    # Inherit only known matching access rules. Do not copy or edit overwrites.
    if signature != (_overwrite_signature(category) if category else ()):
        raise ValueError("Automatic creation requires a primary channel with category-synced or default access. Select an existing channel instead.")
    if access.bot_member is None:
        raise ValueError("I could not resolve my server member permissions.")
    for member in (access.user, access.bot_member):
        perms = category.permissions_for(member) if category else member.guild_permissions
        if not perms.manage_channels or not primary.permissions_for(member).manage_channels:
            raise ValueError("You and the bot need Manage Channels to create language channels.")
    return category, signature


def _language_role_overwrites(access, primary, category, role):
    guild = access.guild
    # Only narrow access from an uncustomized, public primary. Never broaden
    # access to an existing private or specially configured conversation.
    if _overwrite_signature(primary) or (category and _overwrite_signature(category)):
        raise ValueError("Role-restricted creation requires a primary without custom access rules.")
    if not guild.default_role.permissions.view_channel:
        raise ValueError("Role-restricted creation requires a public primary channel.")
    if (role is None or role.id == guild.id or role.managed or role.permissions.value != 0):
        raise ValueError("Choose an unmanaged language-only role with no server permissions.")
    for member in (access.user, access.bot_member):
        if not member.guild_permissions.manage_roles or not primary.permissions_for(member).manage_roles:
            raise ValueError("You and the bot need Manage Roles for role-restricted creation.")
        if category and not category.permissions_for(member).manage_roles:
            raise ValueError("You and the bot need Manage Roles in the primary category.")
        if member.id != guild.owner_id and not member.top_role > role:
            raise ValueError("The language role must be below both your and the bot's highest roles.")
    if not access.user.guild_permissions.administrator and role.id not in {r.id for r in access.user.roles}:
        raise ValueError("You must already hold the selected language role or be an administrator.")
    return _visibility_overwrites(guild, role, access.bot_member)


def _creation_plan(access, primary_id, language, snapshot, channels, *, role=None):
    primary = channels.get(primary_id)
    if not isinstance(primary, discord.TextChannel):
        raise ValueError("The primary channel is no longer available.")
    name = f"toffee-{language}-{primary_id}"
    matches = [channel for channel in channels.values()
               if channel.name == name and channel.category_id == primary.category_id]
    if matches:
        linked = {channel_id for channel_id, code, is_primary, enabled in snapshot[3]
                  if code == language and enabled and not is_primary}
        if len(matches) != 1 or not isinstance(matches[0], discord.TextChannel) or matches[0].id not in linked:
            raise ValueError(f"#{name} already exists. Select the channel explicitly instead of creating it again.")
        if role is None:
            return SetupChannelCreation(name, language, primary.category_id, (), primary.nsfw, matches[0].id)
        category, signature = _creation_context(access, primary, channels)
        restricted = _permission_signature(_language_role_overwrites(access, primary, category, role))
        if _overwrite_signature(matches[0]) != restricted:
            raise ValueError("The existing channel has different access rules. Existing permissions will not be changed.")
        return SetupChannelCreation(name, language, primary.category_id, signature, primary.nsfw,
                                    matches[0].id, role.id, restricted)
    category, signature = _creation_context(access, primary, channels)
    restricted = _permission_signature(_language_role_overwrites(access, primary, category, role)) if role else signature
    return SetupChannelCreation(name, language, category.id if category else None, signature, primary.nsfw,
                                role_id=role.id if role else None, new_overwrites=restricted)


def _setup_language_role(guild, role_id):
    role = next((role for role in guild.roles if role.id == role_id), None)
    if role is None:
        raise ValueError("The selected language role no longer exists.")
    return role


class GuidedSetupView(discord.ui.View):
    def __init__(self, bot, interaction, primary_id, primary_language, destinations, snapshot, *, creation=None,
                 self_service=False, access_revision=None):
        super().__init__(timeout=180)
        self.bot = bot
        self.requester_id = interaction.user.id
        self.guild_id = interaction.guild.id
        self.primary_id = primary_id
        self.primary_language = primary_language
        self.destinations = destinations
        self.snapshot = snapshot
        self.creation = creation
        self.self_service = self_service
        self.access_revision = access_revision
        self.finished = False

    async def interaction_check(self, interaction):
        if (interaction.user.id != self.requester_id or interaction.guild_id != self.guild_id
                or not _member_can_manage_guild(interaction)
                or not self.bot.guild_access_allowed(self.guild_id)):
            await interaction.response.send_message("This setup is not available to you.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Confirm setup", style=discord.ButtonStyle.success)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self.interaction_check(interaction):
            return
        if self.finished:
            await interaction.response.send_message("This setup has already been handled.", ephemeral=True)
            return
        self.finished = True
        await interaction.response.defer()
        created = None
        attempted_creation = False
        try:
            lock = guild_setup_lock(self.guild_id)
            async with lock:
                if self.self_service and (self.access_revision is None or
                        await self.bot.store.room_access_revision(self.guild_id) != self.access_revision):
                    raise ValueError("Language access changed after preview. Run /setup again.")
                destinations = list(self.destinations)
                access = await _fresh_setup_access(self.bot, interaction)
                resolved = await _fresh_setup_channels(access.guild)
                created_channel_id = None
                snapshot, _, channels = await _setup_preview(
                    self.bot, access, self.primary_id, self.primary_language, destinations, resolved=resolved,
                )
                if snapshot != self.snapshot:
                    raise ValueError("The room changed after preview. Run /setup again.")
                if self.creation:
                    role = _setup_language_role(access.guild, self.creation.role_id) if self.creation.role_id else None
                    plan = _creation_plan(access, self.primary_id, self.creation.language, snapshot, resolved, role=role)
                    if plan != self.creation:
                        raise ValueError("The channel creation plan changed. Run /setup again.")
                    if self.self_service:
                        if not plan.role_id or plan.nsfw:
                            raise ValueError("Self-service requires a non-age-restricted language channel and a dedicated role.")
                        _validate_self_service_scope(plan.role_id, resolved, plan.existing_id)
                    channel_id = plan.existing_id
                    if channel_id is None:
                        attempted_creation = True
                        options = {}
                        if role:
                            options["overwrites"] = _language_role_overwrites(
                                access, resolved[self.primary_id], resolved.get(plan.category_id), role,
                            )
                        created = await access.guild.create_text_channel(
                            plan.name, category=resolved.get(plan.category_id), nsfw=plan.nsfw,
                            reason="ToffeeTranslate guided setup confirmed", **options,
                        )
                        channel_id = created.id
                        access = await _fresh_setup_access(self.bot, interaction)
                        resolved = await _fresh_setup_channels(access.guild)
                        primary = resolved.get(self.primary_id)
                        _, signature = _creation_context(access, primary, resolved)
                        new_channel = resolved.get(channel_id)
                        if (not isinstance(new_channel, discord.TextChannel)
                                or primary.category_id != plan.category_id or primary.nsfw != plan.nsfw
                                or signature != plan.overwrites or new_channel.category_id != plan.category_id
                                or _overwrite_signature(new_channel) != plan.new_overwrites
                                or new_channel.nsfw != plan.nsfw or new_channel.name != plan.name):
                            raise ValueError("Channel access changed during creation. No new links were saved.")
                    created_channel_id = channel_id
                    if channel_id in dict(destinations) and dict(destinations)[channel_id] != plan.language:
                        raise ValueError("The selected channel has a conflicting language.")
                    if channel_id not in dict(destinations):
                        destinations.append((channel_id, plan.language))
                    snapshot, _, channels = await _setup_preview(
                        self.bot, access, self.primary_id, self.primary_language, destinations, resolved=resolved,
                    )
                    if snapshot != self.snapshot:
                        raise ValueError("The room changed after preview. Run /setup again.")
                for webhook_channel_id in (self.primary_id, *(item[0] for item in destinations)):
                    await self.bot.bridge_webhooks.ensure_with_retry(channels[webhook_channel_id])
                access = await _fresh_setup_access(self.bot, interaction)
                resolved = await _fresh_setup_channels(access.guild)
                snapshot, _, _ = await _setup_preview(
                    self.bot, access, self.primary_id, self.primary_language, destinations, resolved=resolved,
                )
                if snapshot != self.snapshot:
                    raise ValueError("The room changed after preview. Run /setup again.")
                if created or (self.creation and self.creation.role_id):
                    primary = resolved.get(self.primary_id)
                    category, signature = _creation_context(access, primary, resolved)
                    new_channel = resolved.get(created.id if created else self.creation.existing_id)
                    expected = self.creation.new_overwrites
                    if self.creation.role_id:
                        role = _setup_language_role(access.guild, self.creation.role_id)
                        if _permission_signature(_language_role_overwrites(access, primary, category, role)) != expected:
                            raise ValueError("Language role access changed during setup. No new links were saved.")
                    if (not isinstance(new_channel, discord.TextChannel)
                            or primary.category_id != self.creation.category_id or primary.nsfw != self.creation.nsfw
                            or signature != self.creation.overwrites
                            or new_channel.category_id != self.creation.category_id
                            or _overwrite_signature(new_channel) != expected
                            or new_channel.nsfw != self.creation.nsfw or new_channel.name != self.creation.name):
                        raise ValueError("Channel access changed during setup. No new links were saved.")
                options = {}
                if self.self_service:
                    _validate_self_service_scope(self.creation.role_id, resolved, created_channel_id)
                    options["self_service_role"] = (created_channel_id, self.creation.role_id)
                    options["expected_access_revision"] = self.access_revision
                await self.bot.store.link_translation_channels(
                    self.guild_id, self.primary_id, destinations,
                    self.requester_id, self.primary_language, expected_snapshot=self.snapshot, **options,
                )
                result = "Translation room configured. Existing unselected channels and permissions were preserved."
                if created:
                    result += f" Created <#{created.id}>."
                if self.self_service:
                    result += " Self-service role access authorized."
        except ValueError as exc:
            result = str(exc)
            if attempted_creation:
                result += " A new channel may remain; inspect it and select it explicitly when retrying."
        except (discord.HTTPException, RuntimeError, sqlite3.Error):
            log.exception("Guided room setup failed for guild %s", self.guild_id)
            result = "Setup could not finish. Check the current room using /mirror list before retrying."
            if attempted_creation:
                result += " A new channel may remain; inspect it and select it explicitly when retrying."
        finally:
            self.stop()
        await interaction.edit_original_response(content=result, view=None)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.finished:
            await interaction.response.send_message("This setup has already been handled.", ephemeral=True)
            return
        self.finished = True
        self.stop()
        await interaction.response.edit_message(content="Setup cancelled. No room changes were made.", view=None)


class AdminCog(commands.Cog):
    autotranslate = app_commands.Group(name="autotranslate", description="Configure legacy same-channel passive translation")
    mirror = app_commands.Group(name="mirror", description="Configure bidirectional multilingual translation rooms")
    guildconfig = app_commands.Group(name="guildconfig", description="Configure this server's translation bot")
    models = app_commands.Group(name="models", description="Inspect or install local translation models")

    def __init__(self, bot):
        self.bot = bot

        async def mirror_context_callback(interaction: discord.Interaction, message: discord.Message) -> None:
            await self.mirror_channel_context(interaction, message)

        mirror_context_callback = app_commands.guild_only()(mirror_context_callback)
        mirror_context_callback = app_commands.default_permissions(manage_guild=True)(mirror_context_callback)
        self.mirror_context = app_commands.ContextMenu(name="Auto-Translate Channel", callback=mirror_context_callback)

    async def cog_load(self) -> None:
        self.bot.tree.add_command(self.mirror_context)

    async def cog_unload(self) -> None:
        self.bot.tree.remove_command(self.mirror_context.name, type=self.mirror_context.type)

    async def _authorize_mutation(self, interaction, channel_id=None) -> bool:
        """Called after deferring, under the guild's mutation lock."""
        try:
            guild, requester = await _fresh_admin(self.bot, interaction)
            if channel_id is not None:
                channel = (await _fresh_setup_channels(guild)).get(channel_id)
                if not isinstance(channel, discord.TextChannel) or not channel.permissions_for(requester).view_channel:
                    raise ValueError("You must be able to view the selected channel.")
        except ValueError as exc:
            await interaction.edit_original_response(content=str(exc))
            return False
        except discord.HTTPException:
            await interaction.edit_original_response(content="Could not verify current server permissions. Try again.")
            return False
        return True

    async def _require_manage_guild(self, interaction: discord.Interaction) -> bool:
        if not _member_can_manage_guild(interaction):
            if interaction.response.is_done():
                await interaction.followup.send("You need **Manage Server** to use this command.", ephemeral=True)
            else:
                await interaction.response.send_message("You need **Manage Server** to use this command.", ephemeral=True)
            return False
        return True

    async def _require_owner(self, interaction: discord.Interaction) -> bool:
        if await self.bot.developer_authorized(interaction.user):
            return True
        await interaction.response.send_message("Developer access required.", ephemeral=True)
        return False

    async def mirror_channel_context(self, interaction: discord.Interaction, message: discord.Message) -> None:
        if not await self._require_manage_guild(interaction):
            return
        if (interaction.guild is None or message.guild is None or interaction.guild.id != message.guild.id
                or interaction.channel_id != message.channel.id
                or not interaction.permissions.view_channel):
            await interaction.response.send_message("This message is unavailable for room setup.", ephemeral=True)
            return

        current_room = await self.bot.store.get_translation_room_for_channel(interaction.guild.id, message.channel.id)
        if current_room:
            intro = (
                f"{message.channel.mention} is already in translation room **#{current_room.room_id}**, whose primary "
                f"channel is <#{current_room.primary_channel_id}> (**{language_name(current_room.primary_language)} display**).\n\n"
                "Choose the language of the **new channel** you want to add:"
            )
        else:
            intro = (
                f"Create a translation room from {message.channel.mention}. This channel becomes **General / English display**. "
                "People can still type any language in it; English is the display target and ambiguity fallback.\n\n"
                "Choose the language for the channel you want to link:"
            )
        view = MirrorLanguagePickerView(
            self.bot,
            requester_id=interaction.user.id,
            guild_id=interaction.guild.id,
            source_channel_id=message.channel.id,
        )
        await interaction.response.send_message(intro, view=view, ephemeral=True)

    @app_commands.command(name="setup", description="Preview and configure a multilingual room")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.autocomplete(primary_language=language_autocomplete, target=language_autocomplete,
                               target2=language_autocomplete, target3=language_autocomplete,
                               create_language=language_autocomplete)
    @app_commands.describe(create_language="Optionally create one language channel alongside the primary",
                           create_role="Optional language-only role allowed to view the new channel",
                           self_service="Allow server members to opt into the dedicated language role")
    async def guided_setup(
        self, interaction: discord.Interaction, primary: discord.TextChannel,
        primary_language: str, destination: discord.TextChannel | None = None, target: str | None = None,
        destination2: discord.TextChannel | None = None, target2: str | None = None,
        destination3: discord.TextChannel | None = None, target3: str | None = None,
        create_language: str | None = None, create_role: discord.Role | None = None,
        self_service: bool = False,
    ) -> None:
        if not await self._require_manage_guild(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            code = supported_language(primary_language)
            if not code:
                raise ValueError("Choose a valid primary language.")
            new_code = supported_language(create_language) if create_language else None
            if create_language is not None and not new_code:
                raise ValueError("Choose a valid language for the new channel.")
            if create_role is not None and not new_code:
                raise ValueError("Choose create_language when selecting a new channel's language role.")
            if self_service and create_role is None:
                raise ValueError("Self-service requires an explicitly selected dedicated language role.")
            access_revision = await self.bot.store.room_access_revision(interaction.guild_id) if self_service else None
            destinations = _setup_destinations(primary.id, (
                (destination, target), (destination2, target2), (destination3, target3),
            ), allow_empty=bool(new_code))
            access = await _fresh_setup_access(self.bot, interaction)
            resolved = await _fresh_setup_channels(access.guild)
            snapshot, preview, _ = await _setup_preview(
                self.bot, access, primary.id, code, destinations, resolved=resolved,
            )
            role = _setup_language_role(access.guild, create_role.id) if create_role is not None else None
            creation = _creation_plan(access, primary.id, new_code, snapshot, resolved, role=role) if new_code else None
            if creation:
                if creation.existing_id is not None:
                    if creation.existing_id in dict(destinations) and dict(destinations)[creation.existing_id] != new_code:
                        raise ValueError("The selected channel has a conflicting language.")
                    preview += f"\nReuse existing <#{creation.existing_id}>."
                else:
                    location = f"<#{creation.category_id}>" if creation.category_id else "no category"
                    access = f"only <@&{creation.role_id}>, the bot and administrators" if creation.role_id else "inherited/default access"
                    preview += f"\nCreate #{creation.name} — {language_name(new_code)} ({location}, {access})."
                if creation.role_id:
                    preview += "\nLanguage role access is opt-in. Existing channels and member roles will not be changed."
                if self_service:
                    if creation.nsfw:
                        raise ValueError("Self-service is not available for age-restricted channels.")
                    _validate_self_service_scope(creation.role_id, resolved, creation.existing_id)
                    preview += "\nAuthorize any member who can read the public primary to opt into this dedicated role. Do not use it for other access or external integrations."
                if len(preview) > 1900:
                    raise ValueError("The room is too large to preview safely with this setup command.")
        except ValueError as exc:
            await interaction.edit_original_response(content=str(exc))
            return
        except discord.HTTPException:
            await interaction.edit_original_response(content="Could not inspect the server channels. Run /setup again.")
            return
        view = GuidedSetupView(self.bot, interaction, primary.id, code, destinations, snapshot,
                               creation=creation, self_service=self_service, access_revision=access_revision)
        await interaction.edit_original_response(content=preview, view=view)

    @mirror.command(name="disable-role-access", description="Stop future self-service role changes for a channel")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    async def disable_role_access(self, interaction: discord.Interaction, channel: discord.TextChannel) -> None:
        if not await self._require_manage_guild(interaction):
            return
        if not channel.permissions_for(interaction.user).view_channel:
            await interaction.response.send_message("You must be able to view that channel.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        lock = guild_setup_lock(interaction.guild_id)
        async with lock:
            if not await self._authorize_mutation(interaction, channel.id):
                return
            changed = await self.bot.store.revoke_room_language_role(interaction.guild_id, channel.id)
        message = ("Self-service access disabled. Existing role memberships and permissions are unchanged."
                   if changed else "No self-service access is configured for that channel. Pending authorization previews were invalidated.")
        await interaction.edit_original_response(content=message)

    @mirror.command(name="add", description="Link a channel into a bidirectional translated room")
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.describe(
        source="Primary channel or any channel already in the room",
        destination="Channel to add to the room",
        target="Language users should read in the destination channel",
    )
    @app_commands.autocomplete(target=language_autocomplete)
    async def mirror_add(
        self,
        interaction: discord.Interaction,
        source: discord.TextChannel,
        destination: discord.TextChannel,
        target: str,
    ) -> None:
        if not await self._require_manage_guild(interaction):
            return
        target_code = supported_language(target)
        if not target_code:
            await interaction.response.send_message("Choose a valid target language.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            result = await _configure_room_link(
                self.bot,
                interaction,
                source_channel_id=source.id,
                destination_channel_id=destination.id,
                target_language=target_code,
                requester_id=interaction.user.id,
            )
        except ValueError as exc:
            await interaction.edit_original_response(content=str(exc))
            return
        await interaction.edit_original_response(content=result)

    @mirror.command(name="remove", description="Remove one non-primary channel from its translation room")
    @app_commands.default_permissions(manage_guild=True)
    async def mirror_remove(self, interaction: discord.Interaction, channel: discord.TextChannel) -> None:
        if not await self._require_manage_guild(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with guild_setup_lock(interaction.guild_id):
            if not await self._authorize_mutation(interaction, channel.id):
                return
            result = await self.bot.store.remove_translation_room_channel(interaction.guild_id, channel.id)
        if result == "primary":
            await interaction.edit_original_response(content="That is the primary channel. Use `/mirror delete-room` if you want to remove the whole room.")
        elif result == "missing":
            await interaction.edit_original_response(content="That channel is not part of a translation room.")
        else:
            await interaction.edit_original_response(content=f"Removed {channel.mention} from its translation room.")

    @mirror.command(name="delete-room", description="Delete the translation room containing this channel")
    @app_commands.default_permissions(manage_guild=True)
    async def mirror_delete_room(self, interaction: discord.Interaction, channel: discord.TextChannel) -> None:
        if not await self._require_manage_guild(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with guild_setup_lock(interaction.guild_id):
            if not await self._authorize_mutation(interaction, channel.id):
                return
            deleted = await self.bot.store.delete_translation_room_for_channel(interaction.guild_id, channel.id)
        await interaction.edit_original_response(content="Translation room deleted." if deleted else "That channel is not part of a translation room.")

    @mirror.command(name="language", description="Change the language of any linked channel")
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.autocomplete(target=language_autocomplete)
    async def mirror_language(self, interaction: discord.Interaction, channel: discord.TextChannel, target: str) -> None:
        if not await self._require_manage_guild(interaction):
            return
        target_code = supported_language(target)
        if not target_code:
            await interaction.response.send_message("Choose a valid target language.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with guild_setup_lock(interaction.guild_id):
            if not await self._authorize_mutation(interaction, channel.id):
                return
            changed = await self.bot.store.set_translation_room_channel_language(interaction.guild_id, channel.id, target_code)
        await interaction.edit_original_response(content=(
            f"{channel.mention} now receives room messages in **{language_name(target_code)}**."
            if changed else "That channel is not part of a translation room."
        ))

    @mirror.command(name="list", description="List bidirectional translation rooms")
    @app_commands.default_permissions(manage_guild=True)
    async def mirror_list(self, interaction: discord.Interaction) -> None:
        if not await self._require_manage_guild(interaction):
            return
        rooms = await self.bot.store.list_translation_rooms(interaction.guild_id)
        if not rooms:
            await interaction.response.send_message("No translation rooms are configured.", ephemeral=True)
            return
        blocks = []
        for room, members in rooms[:20]:
            parts = []
            for member in members:
                primary = " (primary)" if member.is_primary else ""
                parts.append(f"<#{member.channel_id}> — **{language_name(member.language)}**{primary}")
            blocks.append(f"**Room #{room.room_id}**\n" + "\n".join(parts))
        await interaction.response.send_message("\n\n".join(blocks)[:3900], ephemeral=True)

    @autotranslate.command(name="add", description="Enable legacy passive translation in a text channel")
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.describe(
        channel="Channel to watch",
        targets="Comma-separated target languages, e.g. es,fr,de",
        source="Source language or auto",
        reply_mode="Reply to each source message, or post normally in the channel",
        translate_bots="Also translate messages sent by other bots",
    )
    @app_commands.autocomplete(source=source_language_autocomplete)
    @app_commands.choices(
        reply_mode=[
            app_commands.Choice(name="Reply to source message", value="reply"),
            app_commands.Choice(name="Post in channel", value="channel"),
        ]
    )
    async def autotranslate_add(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
        targets: str,
        source: str = "auto",
        reply_mode: str = "reply",
        translate_bots: bool = False,
    ) -> None:
        if not await self._require_manage_guild(interaction):
            return
        try:
            parsed_targets = parse_targets(targets)
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        source_code = normalize_language(source)
        if not source_code:
            await interaction.response.send_message("Invalid source language.", ephemeral=True)
            return
        rule = ChannelRule(
            guild_id=interaction.guild_id,
            channel_id=channel.id,
            enabled=True,
            target_languages=parsed_targets,
            source_language=None if source_code == "auto" else source_code,
            translate_bots=translate_bots,
            reply_mode=reply_mode,
        )
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with guild_setup_lock(interaction.guild_id):
            if not await self._authorize_mutation(interaction, channel.id):
                return
            await self.bot.store.save_channel_rule(rule)
        names = ", ".join(f"{language_name(code)} (`{code}`)" for code in parsed_targets)
        await interaction.edit_original_response(
            content=f"Auto-translation enabled in {channel.mention} → {names}. Source: **{language_name(rule.source_language) if rule.source_language else 'automatic'}**.",
        )

    @autotranslate.command(name="remove", description="Disable passive translation in a text channel")
    @app_commands.default_permissions(manage_guild=True)
    async def autotranslate_remove(self, interaction: discord.Interaction, channel: discord.TextChannel) -> None:
        if not await self._require_manage_guild(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with guild_setup_lock(interaction.guild_id):
            if not await self._authorize_mutation(interaction, channel.id):
                return
            await self.bot.store.delete_channel_rule(interaction.guild_id, channel.id)
        await interaction.edit_original_response(content=f"Auto-translation removed from {channel.mention}.")

    @autotranslate.command(name="list", description="List passive translation channels")
    @app_commands.default_permissions(manage_guild=True)
    async def autotranslate_list(self, interaction: discord.Interaction) -> None:
        if not await self._require_manage_guild(interaction):
            return
        rules = await self.bot.store.list_channel_rules(interaction.guild_id)
        if not rules:
            await interaction.response.send_message("No auto-translation channels are configured.", ephemeral=True)
            return
        lines = []
        for rule in rules:
            targets = ", ".join(rule.target_languages)
            source = rule.source_language or "auto"
            lines.append(f"<#{rule.channel_id}> • `{source}` → `{targets}` • {rule.reply_mode} • {'on' if rule.enabled else 'off'}")
        await interaction.response.send_message("\n".join(lines[:40]), ephemeral=True)

    @guildconfig.command(name="set", description="Set server-wide defaults")
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.autocomplete(default_target=language_autocomplete)
    async def guildconfig_set(
        self,
        interaction: discord.Interaction,
        default_target: str,
        enabled: bool = True,
        reaction_translation: bool = True,
    ) -> None:
        if not await self._require_manage_guild(interaction):
            return
        code = normalize_language(default_target)
        if not code or code == "auto":
            await interaction.response.send_message("Invalid default target language.", ephemeral=True)
            return
        value = GuildSettings(
            guild_id=interaction.guild_id,
            enabled=enabled,
            default_target=code,
            reaction_enabled=reaction_translation,
        )
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with guild_setup_lock(interaction.guild_id):
            if not await self._authorize_mutation(interaction):
                return
            await self.bot.store.save_guild(value)
        await interaction.edit_original_response(content=f"Server translation is **{'enabled' if enabled else 'disabled'}**. Default target: **{language_name(code)}**. Flag-reaction translation: **{'on' if reaction_translation else 'off'}**.")

    @guildconfig.command(name="show", description="Show this server's translation defaults")
    @app_commands.default_permissions(manage_guild=True)
    async def guildconfig_show(self, interaction: discord.Interaction) -> None:
        if not await self._require_manage_guild(interaction):
            return
        value = await self.bot.store.get_guild(interaction.guild_id)
        await interaction.response.send_message(
            f"Translation: **{'enabled' if value.enabled else 'disabled'}**\n"
            f"Default target: **{language_name(value.default_target)}** (`{value.default_target}`)\n"
            f"Flag-reaction translation: **{'on' if value.reaction_enabled else 'off'}",
            ephemeral=True,
        )

    @models.command(name="list", description="List installed Argos translation model paths")
    async def models_list(self, interaction: discord.Interaction) -> None:
        if not await self._require_owner(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        pairs = sorted(await self.bot.engine.installed_pairs())
        if not pairs:
            await interaction.followup.send("No translation models are installed yet.", ephemeral=True)
            return
        text = "\n".join(f"`{a}` → `{b}`" for a, b in pairs)
        if len(text) > 3800:
            text = text[:3800] + "\n…"
        await interaction.followup.send(f"Installed/available model paths:\n{text}", ephemeral=True)

    @models.command(name="install", description="Install one direct Argos model pair on the VPS")
    @app_commands.autocomplete(source=language_autocomplete, target=language_autocomplete)
    async def models_install(self, interaction: discord.Interaction, source: str, target: str) -> None:
        if not await self._require_owner(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        from ..translator import TranslationError

        try:
            changed = await self.bot.engine.install_pair(source, target)
            await interaction.followup.send(
                "Model installed." if changed else "That translation path is already available.", ephemeral=True
            )
        except TranslationError:
            await interaction.followup.send("Model install failed. Review the operator diagnostics.", ephemeral=True)

    @app_commands.command(name="stats", description="Show this server's local translation usage counters")
    @app_commands.default_permissions(manage_guild=True)
    async def stats(self, interaction: discord.Interaction, days: app_commands.Range[int, 1, 365] = 30) -> None:
        if not await self._require_manage_guild(interaction):
            return
        usage = await self.bot.store.get_usage(interaction.guild_id, days)
        await interaction.response.send_message(
            f"Last **{days}** day(s): **{usage['translations']:,}** translations • **{usage['characters']:,}** characters • **{usage['errors']:,}** errors.",
            ephemeral=True,
        )

    @app_commands.command(name="performance", description="Show rolling translation latency for the progressive room pipeline")
    @app_commands.default_permissions(manage_guild=True)
    async def performance(self, interaction: discord.Interaction) -> None:
        if not await self._require_owner(interaction):
            return
        snapshot = self.bot.engine.performance_snapshot()
        if not snapshot:
            await interaction.response.send_message(
                "No progressive translation timing samples have been recorded since startup.",
                ephemeral=True,
            )
            return
        labels = {
            "room_first_visible": "First visible",
            "google_nmt": "Google NMT target",
            "deepl_fast": "DeepL target",
            "fastmt_batch": "Local FastMT hedge",
            "gemini_quality": "Gemini contextual quality",
            "google_tllm_quality": "Google Translation LLM quality",
            "qwen_semantic": "Local Qwen semantic fallback",
            "refine_fastmt": "Refined local MT",
            "room_fast_finalized": "Fast-stage convergence",
            "room_final_quality": "Final quality edit",
        }
        lines = []
        for metric in (
            "room_first_visible", "google_nmt", "deepl_fast", "fastmt_batch",
            "gemini_quality", "google_tllm_quality", "qwen_semantic", "refine_fastmt",
            "room_fast_finalized", "room_final_quality",
        ):
            data = snapshot.get(metric)
            if not data:
                continue
            lines.append(
                f"**{labels[metric]}:** median {data['median_ms']:.0f} ms • p95 {data['p95_ms']:.0f} ms • n={data['count']}"
            )
        await interaction.response.send_message(
            "**Progressive translation performance (RAM-only, since startup)**\n" + "\n".join(lines),
            ephemeral=True,
        )

    @app_commands.command(name="health", description="Show bot, SQLite, provider, and translation-engine status")
    async def health(self, interaction: discord.Interaction) -> None:
        if not await self._require_owner(interaction):
            return
        latency_ms = round(self.bot.latency * 1000)
        pairs = await self.bot.engine.installed_pairs()
        qwen = await self.bot.engine.primary_status()
        fastmt = await self.bot.engine.fastmt_status()
        cloud = await self.bot.engine.cloud_statuses()
        rooms = await self.bot.store.list_translation_rooms(interaction.guild_id) if interaction.guild_id else []
        qwen_state = "ready" if qwen.ready else qwen.detail
        cloud_lines = []
        for provider in cloud:
            latency = f" • last {provider.last_latency_ms:.0f} ms" if provider.last_latency_ms is not None else ""
            cloud_lines.append(f"{provider.name}: **{provider.detail}**{latency}")
        await interaction.response.send_message(
            f"Discord: **online** ({latency_ms} ms)\nLocal SQLite: **online**\n"
            f"Adaptive cloud boost: **{'enabled' if self.bot.settings.enable_cloud_boost else 'disabled'}** • fast mode **{self.bot.settings.fast_cloud_provider}**\n"
            + "\n".join(cloud_lines) + "\n"
            f"Local FastMT hedge: **{fastmt.detail}** • {fastmt.compute_type}\n"
            f"Quality refinement: **{self.bot.settings.quality_refinement_mode}**\n"
            f"Local Qwen3.5 safety tier: **{qwen_state}**\n"
            f"Qwen model: **{'installed' if qwen.model_present else 'missing'}** • runtime: **{qwen.runtime}** ({'installed' if qwen.server_present else 'missing'})\n"
            f"Application emoji bridge: **{'enabled' if self.bot.settings.enable_application_emoji_bridge else 'disabled'}** • mapped **{self.bot.app_emojis.mapped_count}**\n"
            f"M2M100 fallback: **{'enabled' if self.bot.engine.m2m100.enabled else 'disabled'}**\n"
            f"Argos installed fallback paths: **{len(pairs)}**\nTranslation rooms: **{len(rooms)}**",
            ephemeral=True,
        )


async def setup(bot) -> None:
    await bot.add_cog(AdminCog(bot))
