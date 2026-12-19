from __future__ import annotations

import asyncio
import logging
import sqlite3

import discord
from discord import app_commands
from discord.ext import commands, tasks

from ..room_access import guild_setup_lock

log = logging.getLogger(__name__)
PAGE_SIZE = 10
BAN_RETRY_SECONDS = 60
LEAVE_TIMEOUT_SECONDS = 15


def known_guilds(bot) -> list[int]:
    return sorted({guild.id for guild in bot.guilds} | set(bot.guild_controls))


def _control_revision(bot, guild_id: int) -> int:
    return bot.guild_control_revisions.get(guild_id, 0)


def _advance_control_revision(bot, guild_id: int) -> None:
    bot.guild_control_revisions[guild_id] = _control_revision(bot, guild_id) + 1


async def _write_control(bot, guild_id: int, status: str, actor_id: int, reason: str = "") -> None:
    """Keep the guild lock until the SQLite write and runtime publication finish."""
    write = asyncio.create_task(asyncio.to_thread(
        bot.store.local.set_developer_control_sync, guild_id, status, actor_id, reason
    ))
    cancelled = False
    # Cancelling a to_thread await cannot stop an already-running SQLite write.
    # Do not release the guild lock or leave the runtime cache out of sync.
    while not write.done():
        try:
            await asyncio.shield(write)
        except asyncio.CancelledError:
            cancelled = True
    write.result()
    if status == "active":
        bot.guild_controls.pop(guild_id, None)
    else:
        bot.guild_controls[guild_id] = status
    _advance_control_revision(bot, guild_id)
    log.info("Developer action %s on guild %s by %s", status, guild_id, actor_id)
    if cancelled:
        raise asyncio.CancelledError


async def update_control(bot, guild_id: int, status: str, actor_id: int, reason: str = "",
                         *, expected_status: str | None = None, expected_revision: int | None = None,
                         authorize=None) -> bool:
    async with guild_setup_lock(guild_id):
        if authorize is not None and not await authorize():
            return False
        if expected_status is not None and bot.guild_controls.get(guild_id, "active") != expected_status:
            return False
        if expected_revision is not None and _control_revision(bot, guild_id) != expected_revision:
            return False
        await _write_control(bot, guild_id, status, actor_id, reason)
        return True


async def _leave_server(guild) -> bool:
    """Bound each attempt; a lost response can safely be retried for a banned guild."""
    try:
        async with asyncio.timeout(LEAVE_TIMEOUT_SECONDS):
            await guild.leave()
        return True
    except discord.NotFound as exc:
        if exc.code == 10004:  # Unknown Guild: already absent.
            return True
        log.warning("Server removal failed for guild %s (HTTP %s, code %s)", guild.id, exc.status, exc.code)
    except discord.HTTPException as exc:
        log.warning("Server removal failed for guild %s (HTTP %s, code %s)", guild.id, exc.status, exc.code)
    except (TimeoutError, OSError):
        log.warning("Server removal temporarily unavailable for guild %s", guild.id)
    return False


async def enforce_banned_guild(bot, guild_id: int) -> None:
    async with guild_setup_lock(guild_id):
        if bot.guild_controls.get(guild_id) != "banned":
            return
        guild = bot.get_guild(guild_id)
        if guild is not None and not getattr(guild, "unavailable", False):
            await _leave_server(guild)


class ActionConfirm(discord.ui.View):
    def __init__(self, panel: DeveloperPanel, action: str, guild_id: int):
        super().__init__(timeout=90)
        self.panel = panel
        self.action = action
        self.guild_id = guild_id
        self.expected_status = panel.bot.guild_controls.get(guild_id, "active")
        self.expected_revision = _control_revision(panel.bot, guild_id)
        self.finished = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.panel.owner_id or not await self.panel.bot.developer_authorized(interaction.user):
            await interaction.response.send_message("Developer access required.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Confirm", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if self.finished:
            await interaction.response.send_message("This confirmation has already been handled.", ephemeral=True)
            return
        self.finished = True
        bot = self.panel.bot
        await interaction.response.defer()
        try:
            async with guild_setup_lock(self.guild_id):
                if interaction.user.id != self.panel.owner_id or not await bot.developer_authorized(interaction.user):
                    result = "Developer access required."
                elif (bot.guild_controls.get(self.guild_id, "active") != self.expected_status
                      or _control_revision(bot, self.guild_id) != self.expected_revision):
                    result = "Server status changed. Reopen /developer to review."
                else:
                    guild = bot.get_guild(self.guild_id)
                    if self.action == "ban":
                        await _write_control(bot, self.guild_id, "banned", interaction.user.id)
                        result = f"Server `{self.guild_id}` banned."
                    elif guild is None:
                        result = "The bot is no longer installed in this server."
                    else:
                        await asyncio.to_thread(
                            bot.store.local.record_developer_action_sync,
                            self.guild_id, interaction.user.id, "leave",
                        )
                        _advance_control_revision(bot, self.guild_id)
                        result = f"Left server `{self.guild_id}`. Settings retained."
                    if guild is not None:
                        removed = await _leave_server(guild)
                        outcome = "leave_confirmed" if removed else "leave_unconfirmed"
                        if self.action == "ban":
                            outcome = "ban_" + outcome
                        if not removed:
                            result = ("Server banned; Discord removal will be retried. Service remains blocked."
                                      if self.action == "ban" else "Discord removal was not confirmed. Settings retained.")
                        try:
                            await asyncio.to_thread(
                                bot.store.local.record_developer_action_sync,
                                self.guild_id, interaction.user.id, outcome,
                            )
                        except sqlite3.Error:
                            log.error("Could not record removal outcome for guild %s", self.guild_id)
                            result += " Audit outcome could not be saved."
        except Exception:
            log.exception("Developer confirmation failed for guild %s", self.guild_id)
            result = "The action could not finish. Reopen /developer to review the current status."
        finally:
            self.stop()
        await interaction.edit_original_response(content=result, embed=None, view=None)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if self.finished:
            await interaction.response.send_message("This confirmation has already been handled.", ephemeral=True)
            return
        self.finished = True
        self.stop()
        await interaction.response.edit_message(content="Cancelled. Run `/developer` to reopen the panel.", embed=None, view=None)


class ServerSelect(discord.ui.Select):
    def __init__(self, panel: DeveloperPanel, ids: list[int]):
        options = []
        for guild_id in ids:
            guild = panel.bot.get_guild(guild_id)
            name = guild.name if guild else "Not installed"
            status = panel.bot.guild_controls.get(guild_id, "active")
            options.append(discord.SelectOption(
                label=name[:95], value=str(guild_id),
                description=f"{guild_id} | {status}"[:100],
                default=guild_id == panel.selected,
            ))
        super().__init__(placeholder="Select a server", options=options, min_values=1, max_values=1)
        self.panel = panel
        self.callback = panel.bind_control(self.select)

    async def select(self, interaction: discord.Interaction) -> None:
        if len(self.values) != 1 or self.values[0] not in {option.value for option in self.options}:
            await interaction.response.send_message("Invalid server selection.", ephemeral=True)
            return
        self.panel.selected = int(self.values[0])
        await self.panel.show(interaction)


class DeveloperPanel(discord.ui.View):
    def __init__(self, bot, owner_id: int, selected: int | None = None):
        super().__init__(timeout=600)
        self.bot = bot
        self.owner_id = owner_id
        self.selected = selected
        self.page = 0
        self.revision = 0
        self.busy = False
        self.retired = False
        self._render_controls()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id or not await self.bot.developer_authorized(interaction.user):
            await interaction.response.send_message("Developer access required.", ephemeral=True)
            return False
        return True

    def retire(self) -> None:
        # Explicit invalidation also covers callbacks already dispatched by Discord.
        self.retired = True
        self.stop()

    def bind_control(self, handler, *, check_status=False):
        revision, selected = self.revision, self.selected
        status = self.bot.guild_controls.get(selected, "active")
        control_revision = _control_revision(self.bot, selected)

        async def dispatch(interaction):
            # An old component must never operate on a newly selected server.
            if self.retired or self.busy or self.revision != revision or self.selected != selected or self.is_finished():
                await interaction.response.send_message("This panel changed. Use its current controls.", ephemeral=True)
                return
            self.busy = True
            try:
                if not await self.interaction_check(interaction):
                    return
                if check_status and (self.bot.guild_controls.get(selected, "active") != status
                                     or _control_revision(self.bot, selected) != control_revision):
                    await interaction.response.send_message("Server status changed. Refresh the panel.", ephemeral=True)
                    return
                await handler(interaction)
            finally:
                self.busy = False

        return dispatch

    def _render_controls(self) -> None:
        self.revision += 1
        self.clear_items()
        ids = known_guilds(self.bot)
        if self.selected is None and ids:
            self.selected = ids[0]
        if self.selected in ids:
            self.page = ids.index(self.selected) // PAGE_SIZE
        self.page = min(self.page, max(0, (len(ids) - 1) // PAGE_SIZE))
        window = ids[self.page * PAGE_SIZE:(self.page + 1) * PAGE_SIZE]
        if window:
            self.add_item(ServerSelect(self, window))

        for label, style, handler, disabled in (
            ("◀ Previous", discord.ButtonStyle.secondary, self.prev_page, self.page == 0),
            ("Next ▶", discord.ButtonStyle.secondary, self.next_page, (self.page + 1) * PAGE_SIZE >= len(ids)),
            ("Refresh", discord.ButtonStyle.secondary, self.refresh, False),
            ("Pause / Resume", discord.ButtonStyle.primary, self.toggle_pause, self.selected is None),
            ("Ban / Unban", discord.ButtonStyle.danger, self.toggle_ban, self.selected is None),
            ("Remove bot", discord.ButtonStyle.danger, self.leave_guild, self.bot.get_guild(self.selected or 0) is None),
            ("Audit log", discord.ButtonStyle.secondary, self.audit, self.selected is None),
        ):
            button = discord.ui.Button(label=label, style=style, disabled=disabled)
            button.callback = self.bind_control(handler, check_status=handler in (
                self.toggle_pause, self.toggle_ban, self.leave_guild,
            ))
            self.add_item(button)

    async def details(self) -> discord.Embed:
        ids = known_guilds(self.bot)
        embed = discord.Embed(title="ToffeeTranslate · Developer", color=discord.Color.blurple())
        embed.description = (
            f"Connected servers: **{len(self.bot.guilds)}** · "
            f"Suspended: **{sum(state == 'paused' for state in self.bot.guild_controls.values())}** · "
            f"Banned: **{sum(state == 'banned' for state in self.bot.guild_controls.values())}**\n"
            f"Page {self.page + 1}/{max(1, (len(ids) + PAGE_SIZE - 1) // PAGE_SIZE)}"
        )
        if self.selected is None:
            embed.add_field(name="Server", value="No servers connected or blocked.", inline=False)
            return embed
        guild = self.bot.get_guild(self.selected)
        state = self.bot.guild_controls.get(self.selected, "active")
        name = guild.name if guild else "Not installed / not accessible"
        embed.add_field(name="Selected server", value=f"**{name}**\nID: `{self.selected}`\nStatus: **{state}**", inline=False)
        if guild is not None:
            embed.add_field(name="Server information", value=f"Members: {guild.member_count or 'Unknown'}\nOwner ID: `{guild.owner_id}`")
            rooms = await self.bot.store.list_translation_rooms(self.selected)
            embed.add_field(name="Linked translation rooms", value=str(len(rooms)))
        usage = await self.bot.store.get_usage(self.selected, 30)
        embed.add_field(name="Last 30 days", value=(
            f"Translations: **{usage['translations']:,}**\n"
            f"Characters: **{usage['characters']:,}**\n"
            f"Errors: **{usage['errors']:,}**"
        ), inline=False)
        embed.set_footer(text="Only the developer account can operate these controls. Changes persist in local SQLite.")
        return embed

    async def show(self, interaction: discord.Interaction, *, deferred=False) -> None:
        if not deferred:
            await interaction.response.defer()
        self._render_controls()
        embed = await self.details()
        if not await self.bot.developer_authorized(interaction.user):
            self.retire()
            await interaction.edit_original_response(content="Developer access required.", embed=None, view=None)
            return
        await interaction.edit_original_response(embed=embed, view=self)

    async def prev_page(self, interaction: discord.Interaction) -> None:
        self.page = max(0, self.page - 1)
        ids = known_guilds(self.bot)
        self.selected = ids[self.page * PAGE_SIZE] if ids else None
        await self.show(interaction)

    async def next_page(self, interaction: discord.Interaction) -> None:
        ids = known_guilds(self.bot)
        self.page = min(self.page + 1, max(0, (len(ids) - 1) // PAGE_SIZE))
        self.selected = ids[self.page * PAGE_SIZE] if ids else None
        await self.show(interaction)

    async def refresh(self, interaction: discord.Interaction) -> None:
        await self.show(interaction)

    async def toggle_pause(self, interaction: discord.Interaction) -> None:
        if self.selected is None:
            return
        state = self.bot.guild_controls.get(self.selected, "active")
        if state == "banned":
            await interaction.response.send_message("Unban this server before changing its service status.", ephemeral=True)
            return
        guild_id = self.selected
        revision = _control_revision(self.bot, guild_id)
        await interaction.response.defer()
        changed = await update_control(self.bot, guild_id, "active" if state == "paused" else "paused",
                                       interaction.user.id, expected_status=state, expected_revision=revision,
                                       authorize=lambda: self.bot.developer_authorized(interaction.user))
        await self.show(interaction, deferred=True)
        if not changed:
            await interaction.followup.send("Server status changed. Review the refreshed panel.", ephemeral=True)

    async def toggle_ban(self, interaction: discord.Interaction) -> None:
        if self.selected is None:
            return
        if self.bot.guild_controls.get(self.selected) == "banned":
            guild_id = self.selected
            revision = _control_revision(self.bot, guild_id)
            await interaction.response.defer()
            changed = await update_control(self.bot, guild_id, "active", interaction.user.id, expected_status="banned",
                                           expected_revision=revision,
                                           authorize=lambda: self.bot.developer_authorized(interaction.user))
            await self.show(interaction, deferred=True)
            if not changed:
                await interaction.followup.send("Server status changed. Review the refreshed panel.", ephemeral=True)
            return
        await interaction.response.edit_message(
            content=f"**Ban server `{self.selected}`?** The bot will leave and block any future invitations until unbanned.",
            embed=None, view=ActionConfirm(self, "ban", self.selected),
        )
        self.retire()

    async def leave_guild(self, interaction: discord.Interaction) -> None:
        if self.selected is None or self.bot.get_guild(self.selected) is None:
            return
        await interaction.response.edit_message(
            content=f"**Leave server `{self.selected}`?** The server may invite the bot again. Its settings are retained.",
            embed=None, view=ActionConfirm(self, "leave", self.selected),
        )
        self.retire()

    async def audit(self, interaction: discord.Interaction) -> None:
        if self.selected is None:
            return
        guild_id = self.selected
        await interaction.response.defer(ephemeral=True, thinking=True)
        rows = await asyncio.to_thread(self.bot.store.local.list_developer_audit_sync, guild_id)
        if not await self.bot.developer_authorized(interaction.user):
            await interaction.edit_original_response(content="Developer access required.")
            return
        lines = [f"`{row['created_at']}` · {row['action']} · by `{row['actor_id']}`" for row in rows]
        await interaction.edit_original_response(
            content=(f"**Audit for `{guild_id}`**\n" + ("\n".join(lines) if lines else "No actions recorded."))[:1900],
            allowed_mentions=discord.AllowedMentions.none(),
        )


class DeveloperCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self) -> None:
        self.retry_banned_guilds.start()

    def cog_unload(self) -> None:
        self.retry_banned_guilds.cancel()

    async def _enforce_bans(self) -> None:
        # Only inspect persisted banned IDs; no network work for active/paused guilds.
        for guild_id, status in tuple(self.bot.guild_controls.items()):
            if status == "banned":
                await enforce_banned_guild(self.bot, guild_id)

    @tasks.loop(seconds=BAN_RETRY_SECONDS)
    async def retry_banned_guilds(self) -> None:
        if self.bot.is_ready():
            await self._enforce_bans()

    @retry_banned_guilds.before_loop
    async def _wait_for_ready(self) -> None:
        await self.bot.wait_until_ready()

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        await self._enforce_bans()

    @commands.Cog.listener()
    async def on_resumed(self) -> None:
        await self._enforce_bans()

    @commands.Cog.listener()
    async def on_guild_join(self, guild: discord.Guild) -> None:
        await enforce_banned_guild(self.bot, guild.id)


    @app_commands.command(name="developer", description="Open the private ToffeeTranslate developer control panel")
    @app_commands.describe(guild_id="Optional server ID to inspect or block, even if the bot has left")
    async def developer(self, interaction: discord.Interaction, guild_id: str | None = None) -> None:
        if not await self.bot.developer_authorized(interaction.user):
            await interaction.response.send_message("Developer access required.", ephemeral=True)
            return
        selected = None
        if guild_id is not None:
            if (not guild_id.isascii() or not guild_id.isdecimal() or len(guild_id) > 19
                    or not (1 <= int(guild_id) < 2**63)):
                await interaction.response.send_message("Provide a valid numeric Discord server ID.", ephemeral=True)
                return
            selected = int(guild_id)
        await interaction.response.defer(ephemeral=True, thinking=True)
        panel = DeveloperPanel(self.bot, interaction.user.id, selected)
        embed = await panel.details()
        if not await self.bot.developer_authorized(interaction.user):
            panel.retire()
            await interaction.edit_original_response(content="Developer access required.")
            return
        await interaction.edit_original_response(embed=embed, view=panel)


async def setup(bot) -> None:
    await bot.add_cog(DeveloperCog(bot))
