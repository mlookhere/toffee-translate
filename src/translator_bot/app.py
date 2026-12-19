from __future__ import annotations

from dotenv import load_dotenv

# Argos reads some environment variables when its modules are imported.
load_dotenv()

import asyncio
import logging
import os

import discord
from discord import app_commands
from discord.ext import commands

from .config import Settings
from .bridge import BridgeWebhookManager
from .app_emoji import ApplicationEmojiBridge
from .db import LocalStore, StateStore
from .logging_setup import configure_logging
from .translator import ArgosEngine

log = logging.getLogger(__name__)


class ToffeeCommandTree(app_commands.CommandTree):
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.guild_id is None or self.client.guild_access_allowed(interaction.guild_id):
            return True
        # The tree-wide check can run before discord.py resolves interaction.command.
        # Only the exact developer slash command may bypass a suspended guild.
        data = interaction.data or {}
        if (
            interaction.type is discord.InteractionType.application_command
            and data.get("type") == discord.AppCommandType.chat_input.value
            and data.get("name") == "developer"
            and await self.client.developer_authorized(interaction.user)
        ):
            return True
        if interaction.type is discord.InteractionType.autocomplete:
            await interaction.response.autocomplete([])
        else:
            await interaction.response.send_message("ToffeeTranslate is unavailable in this server.", ephemeral=True)
        return False


class TranslatorBot(commands.Bot):
    def __init__(self, settings: Settings):
        intents = discord.Intents.default()
        intents.guilds = True
        intents.messages = True
        intents.reactions = True
        intents.message_content = settings.enable_message_content

        super().__init__(
            command_prefix=commands.when_mentioned,
            intents=intents,
            allowed_mentions=discord.AllowedMentions.none(),
            help_command=None,
            tree_cls=ToffeeCommandTree,
        )
        self.settings = settings
        self.guild_controls: dict[int, str] = {}
        # Interaction views never survive a process restart; revisions are runtime-only.
        self.guild_control_revisions: dict[int, int] = {}
        self.store = StateStore(
            LocalStore(settings.local_db_path),
            default_user=settings.default_user_language,
            default_guild=settings.default_guild_language,
            cache_ttl=settings.state_cache_ttl_seconds,
        )
        self.bridge_webhooks = BridgeWebhookManager(self)
        self.app_emojis = ApplicationEmojiBridge(
            self, enabled=settings.enable_application_emoji_bridge
        )
        self.engine = ArgosEngine(
            auto_install=settings.auto_install_models,
            hub_language=settings.model_hub_language,
            workers=settings.translation_workers,
            timeout_seconds=settings.translation_timeout_seconds,
            model_install_timeout_seconds=settings.model_install_timeout_seconds,
            cache_size=settings.cache_size,
            cache_ttl_seconds=settings.cache_ttl_seconds,
            hard_restart_on_timeout=settings.hard_restart_on_translation_timeout,
            qwen_enabled=settings.enable_qwen_primary,
            qwen_model_path=settings.qwen_model_path,
            qwen_runtime=settings.qwen_runtime,
            koboldcpp_path=settings.koboldcpp_path,
            llama_server_path=settings.llama_server_path,
            qwen_host=settings.qwen_host,
            qwen_port=settings.qwen_port,
            qwen_auto_start=settings.qwen_auto_start,
            qwen_cpu_threads=settings.qwen_cpu_threads,
            qwen_blas_threads=settings.qwen_blas_threads,
            qwen_batch_size=settings.qwen_batch_size,
            qwen_smartcache_slots=settings.qwen_smartcache_slots,
            qwen_high_priority=settings.qwen_high_priority,
            qwen_context_size=settings.qwen_context_size,
            qwen_startup_timeout_seconds=settings.qwen_startup_timeout_seconds,
            qwen_request_timeout_seconds=settings.qwen_request_timeout_seconds,
            qwen_queue_timeout_seconds=settings.qwen_queue_timeout_seconds,
            qwen_fanout_batch_size=settings.qwen_fanout_batch_size,
            qwen_cooldown_seconds=settings.qwen_cooldown_seconds,
            qwen_max_output_tokens=settings.qwen_max_output_tokens,
            qwen_temperature=settings.qwen_temperature,
            qwen_top_p=settings.qwen_top_p,
            qwen_log_dir=settings.log_dir,
            cloud_enabled=settings.enable_cloud_boost,
            fast_cloud_provider=settings.fast_cloud_provider,
            google_translate_api_key=settings.google_translate_api_key,
            google_nmt_timeout_seconds=settings.google_nmt_timeout_seconds,
            google_nmt_concurrency=settings.google_nmt_concurrency,
            google_cloud_project_id=settings.google_cloud_project_id,
            google_tllm_location=settings.google_tllm_location,
            google_tllm_timeout_seconds=settings.google_tllm_timeout_seconds,
            quality_cloud_provider=settings.quality_cloud_provider,
            deepl_api_key=settings.deepl_api_key,
            deepl_free_api=settings.deepl_free_api,
            deepl_timeout_seconds=settings.deepl_timeout_seconds,
            deepl_concurrency=settings.deepl_concurrency,
            deepl_model_type=settings.deepl_model_type,
            gemini_api_key=settings.gemini_api_key,
            gemini_model=settings.gemini_model,
            gemini_timeout_seconds=settings.gemini_timeout_seconds,
            cloud_hedge_delay_seconds=settings.cloud_hedge_delay_seconds,
            first_visible_hard_deadline_seconds=settings.first_visible_hard_deadline_seconds,
            provider_circuit_failures=settings.provider_circuit_failures,
            provider_circuit_cooldown_seconds=settings.provider_circuit_cooldown_seconds,
            quality_refinement_mode=settings.quality_refinement_mode,
            fastmt_enabled=settings.enable_fastmt,
            fastmt_model_id=settings.fastmt_model_id,
            fastmt_model_dir=settings.fastmt_model_dir,
            fastmt_compute_type=settings.fastmt_compute_type,
            fastmt_cpu_threads=settings.fastmt_cpu_threads,
            fastmt_beam_size=settings.fastmt_beam_size,
            fastmt_timeout_seconds=settings.fastmt_timeout_seconds,
            fastmt_load_timeout_seconds=settings.fastmt_load_timeout_seconds,
            progressive_refinement=settings.enable_progressive_refinement,
            refinement_queue_timeout_seconds=settings.refinement_queue_timeout_seconds,
            refinement_idle_seconds=settings.refinement_idle_seconds,
            refinement_max_wait_seconds=settings.refinement_max_wait_seconds,
            refinement_max_chars=settings.refinement_max_chars,
            m2m100_enabled=settings.enable_m2m100_fallback,
            m2m100_model_id=settings.m2m100_model_id,
            m2m100_cache_dir=settings.m2m100_cache_dir,
            m2m100_device=settings.m2m100_device,
            m2m100_cpu_threads=settings.m2m100_cpu_threads,
            m2m100_load_timeout_seconds=settings.m2m100_load_timeout_seconds,
        )
        self._primary_warm_task = None
        self._fastmt_warm_task = None
        self._emoji_warm_task = None
        self._cloud_warm_task = None

    async def _warm_primary_engine(self) -> None:
        # FastMT owns the first-visible critical path. On a 4-vCPU machine, loading
        # Qwen at the same time only steals CPU and memory bandwidth from the model
        # that users are actually waiting on. Give FastMT startup priority, then
        # warm Qwen as the background semantic-quality tier.
        if self._fastmt_warm_task is not None and not self._fastmt_warm_task.done():
            try:
                await asyncio.shield(self._fastmt_warm_task)
            except Exception:
                # _warm_fastmt already logs its own failure. Qwen should still be
                # allowed to start so direct/context translation remains available.
                pass
        try:
            await self.engine.prepare_primary()
        except Exception as exc:
            # This must never keep the Discord bot offline; M2M100/Argos remain
            # available while an admin installs or repairs the local Qwen runtime.
            log.warning("Local Qwen warm-up unavailable; fallbacks remain active: %s", exc)

    async def _warm_fastmt(self) -> None:
        try:
            await self.engine.prepare_fastmt()
        except Exception as exc:
            # FastMT is optional during upgrades. Do not block Discord startup; the
            # admin can install it with models.ps1 fastmt while legacy fallbacks remain.
            log.warning("FastMT warm-up unavailable: %s", exc)

    async def _warm_cloud(self) -> None:
        try:
            states = await self.engine.prepare_cloud()
            ready = ", ".join(name for name, ok in states.items() if ok) or "none"
            log.info("Cloud provider connection warm-up complete: %s", ready)
        except Exception as exc:
            log.warning("Cloud provider warm-up unavailable; local translation remains active: %s", exc)

    async def _warm_application_emojis(self) -> None:
        try:
            await self.app_emojis.prepare()
        except Exception as exc:
            # Emoji bridging is cosmetic and must never block Discord startup.
            log.warning("Application emoji cache warm-up unavailable: %s", exc)

    def guild_access_allowed(self, guild_id: int | None) -> bool:
        return guild_id is None or self.guild_controls.get(guild_id) not in {"paused", "banned"}

    async def developer_authorized(self, user: discord.abc.User) -> bool:
        return user.id in self.settings.owner_ids or await self.is_owner(user)

    async def setup_hook(self) -> None:
        await self.store.initialize()
        self.guild_controls = await asyncio.to_thread(self.store.local.list_developer_controls_sync)
        await self.load_extension("translator_bot.cogs.translation")
        await self.load_extension("translator_bot.cogs.admin")
        await self.load_extension("translator_bot.cogs.developer")
        await self.load_extension("translator_bot.cogs.listeners")

        # Start local warm-ups before Discord command synchronization. Network
        # synchronization gives the instant MT model useful time to load in the
        # background before the first human message can arrive. FastMT starts first;
        # _warm_primary_engine waits for it before starting Qwen.
        if self._cloud_warm_task is None and self.settings.enable_cloud_boost and self.settings.cloud_warm_on_start:
            self._cloud_warm_task = asyncio.create_task(self._warm_cloud())
        if self._fastmt_warm_task is None and self.settings.enable_fastmt and self.settings.fastmt_warm_on_start:
            self._fastmt_warm_task = asyncio.create_task(self._warm_fastmt())
        if self._emoji_warm_task is None and self.settings.enable_application_emoji_bridge:
            self._emoji_warm_task = asyncio.create_task(self._warm_application_emojis())
        if self._primary_warm_task is None and self.settings.enable_qwen_primary:
            self._primary_warm_task = asyncio.create_task(self._warm_primary_engine())

        # Always sync global commands so slash commands and message context-menu
        # commands are available in every guild where the app is installed.
        # A development guild is additionally synced for immediate iteration.
        global_synced = await self.tree.sync()
        log.info(
            "Synced %d global application commands: %s",
            len(global_synced),
            ", ".join(f"{cmd.name}[{cmd.type.name}]" for cmd in global_synced),
        )

        if self.settings.dev_guild_id:
            guild = discord.Object(id=self.settings.dev_guild_id)
            self.tree.copy_global_to(guild=guild)
            guild_synced = await self.tree.sync(guild=guild)
            log.info(
                "Synced %d application commands to development guild %s: %s",
                len(guild_synced),
                self.settings.dev_guild_id,
                ", ".join(f"{cmd.name}[{cmd.type.name}]" for cmd in guild_synced),
            )


    async def on_ready(self) -> None:
        if self.user:
            log.info(
                "Ready as %s (%s) | guilds=%d | message_content=%s",
                self.user,
                self.user.id,
                len(self.guilds),
                self.intents.message_content,
            )
            await self.change_presence(
                activity=discord.Activity(type=discord.ActivityType.watching, name="instant multilingual rooms")
            )

    async def on_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
        original = getattr(error, "original", error)
        log.error(
            "Application command error: %s",
            original,
            exc_info=(type(original), original, original.__traceback__),
        )
        message = "Something went wrong while running that command. Check the bot log for details."
        if isinstance(error, app_commands.CommandOnCooldown):
            message = f"That command is cooling down. Try again in {error.retry_after:.1f}s."
        elif isinstance(error, app_commands.MissingPermissions):
            message = "You do not have permission to use that command."

        try:
            if interaction.response.is_done():
                await interaction.followup.send(message, ephemeral=True)
            else:
                await interaction.response.send_message(message, ephemeral=True)
        except discord.HTTPException:
            pass

    async def close(self) -> None:
        warm_tasks = [
            task for task in (self._primary_warm_task, self._fastmt_warm_task, self._emoji_warm_task)
            if task is not None
        ]
        for task in warm_tasks:
            if not task.done():
                task.cancel()
        if warm_tasks:
            await asyncio.gather(*warm_tasks, return_exceptions=True)
        await self.engine.close()
        await super().close()


def main() -> None:
    settings = Settings.load()
    os.environ.setdefault("ARGOS_DEVICE_TYPE", os.getenv("ARGOS_DEVICE_TYPE", "cpu"))
    configure_logging(settings.log_dir, settings.log_level, secrets=(
        settings.discord_token, settings.google_translate_api_key,
        settings.deepl_api_key, settings.gemini_api_key,
    ))
    bot = TranslatorBot(settings)
    bot.run(settings.discord_token, log_handler=None)


if __name__ == "__main__":
    main()
