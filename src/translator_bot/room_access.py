from __future__ import annotations

import asyncio
from weakref import WeakValueDictionary

import discord


_setup_locks = WeakValueDictionary()


def guild_setup_lock(guild_id: int) -> asyncio.Lock:
    # asyncio locks belong to the event loop that awaits them. A retained lock
    # from a stopped loop must not be reused by a new bot or test loop.
    key = (asyncio.get_running_loop(), guild_id)
    return _setup_locks.setdefault(key, asyncio.Lock())


def _overwrite_signature(channel):
    return _permission_signature(channel.overwrites)


def _permission_signature(overwrites):
    return tuple(sorted((target.id, *(value.value for value in overwrite.pair()))
                        for target, overwrite in overwrites.items()))


def _validate_self_service_scope(role_id, channels, allowed_channel_id=None):
    # A zero-permission role can still grant access through channel overwrites.
    for channel in channels.values():
        if channel.id != allowed_channel_id and any(target.id == role_id for target in channel.overwrites):
            raise ValueError("Self-service requires a dedicated role with no access rules in other channels.")


async def _fresh_setup_channels(guild):
    return {channel.id: channel for channel in await guild.fetch_channels()}


def _visibility_overwrites(guild, role, bot_member):
    return {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        role: discord.PermissionOverwrite(view_channel=True),
        bot_member: discord.PermissionOverwrite(view_channel=True),
    }


def _can_request(bot, interaction):
    return (interaction.guild is not None
            and isinstance(interaction.user, discord.Member)
            and not interaction.user.bot
            and not interaction.user.pending
            and interaction.permissions.view_channel
            and interaction.permissions.read_message_history
            and bot.guild_access_allowed(interaction.guild_id))


def access_choice(channel_id, language, role_id):
    return f"{channel_id}:{language}:{role_id}"


async def language_access_options(bot, interaction):
    if not _can_request(bot, interaction):
        return []
    return await bot.store.list_room_language_roles(interaction.guild_id, interaction.channel_id)


async def set_language_access(bot, interaction, selection, enabled):
    """Change only the invoking member's explicitly authorized language role."""
    unavailable = "This language access is unavailable. Run the command in the room's public primary channel."
    if not _can_request(bot, interaction):
        raise ValueError(unavailable)
    guild = interaction.guild
    lock = guild_setup_lock(guild.id)
    async with lock:
        rows = await language_access_options(bot, interaction)
        chosen = next((row for row in rows if access_choice(*row) == selection), None)
        if chosen is None:
            raise ValueError(unavailable)
        channel_id, language, role_id = chosen
        if guild.me is None:
            raise ValueError(unavailable)
        bot_id = guild.me.id
        # REST members resolve roles through their parent guild. Fetch a fresh
        # guild rather than combining fresh members with gateway-cached roles.
        guild = await bot.fetch_guild(guild.id)
        channels = await _fresh_setup_channels(guild)
        roles = {role.id: role for role in guild.roles}
        primary = channels.get(interaction.channel_id)
        target = channels.get(channel_id)
        role = roles.get(role_id)
        default = roles.get(guild.id)
        if (not isinstance(primary, discord.TextChannel) or not isinstance(target, discord.TextChannel)
                or primary.nsfw or target.nsfw or primary.overwrites
                or default is None or not default.permissions.view_channel
                or not default.permissions.read_message_history):
            raise ValueError(unavailable)
        if role is None or role.id == guild.id or role.managed or role.permissions.value != 0:
            raise ValueError(unavailable)

        # REST member lookups do not require the privileged Guild Members intent.
        member = await guild.fetch_member(interaction.user.id)
        bot_member = await guild.fetch_member(bot_id)
        if member.bot or member.pending or member.is_timed_out():
            raise ValueError(unavailable)
        if not (primary.permissions_for(member).view_channel
                and primary.permissions_for(member).read_message_history):
            raise ValueError(unavailable)
        # Reconstruct the bot's hierarchy and permissions with the fresh role list.
        bot_roles = [roles[item.id] for item in bot_member.roles if item.id in roles]
        permissions = discord.Permissions(default.permissions.value)
        for item in bot_roles:
            permissions.value |= item.permissions.value
        if not (permissions.manage_roles or permissions.administrator):
            raise ValueError(unavailable)
        if not bot_roles or not max(bot_roles) > role:
            raise ValueError(unavailable)
        if _overwrite_signature(target) != _permission_signature(_visibility_overwrites(guild, role, bot_member)):
            raise ValueError(unavailable)
        _validate_self_service_scope(role.id, channels, target.id)

        # Re-read authorization after all REST awaits. A stale autocomplete value
        # must never authorize a different role, language or destination.
        if chosen not in await language_access_options(bot, interaction):
            raise ValueError(unavailable)
        if not bot.guild_access_allowed(guild.id):
            raise ValueError(unavailable)
        has_role = any(item.id == role.id for item in member.roles)
        if enabled and not has_role:
            await member.add_roles(role, reason="ToffeeTranslate member language access", atomic=True)
        elif not enabled and has_role:
            await member.remove_roles(role, reason="ToffeeTranslate member language access", atomic=True)
        return channel_id, language
