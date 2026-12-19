from __future__ import annotations

from typing import TYPE_CHECKING

import discord
from discord import app_commands

from .languages import autocomplete_languages, language_name, normalize_language
from .text_utils import chunk_text, sanitize_for_embed
if TYPE_CHECKING:
    from .translator import TranslationResult


async def language_autocomplete(
    interaction: discord.Interaction, current: str
) -> list[app_commands.Choice[str]]:
    del interaction
    return [app_commands.Choice(name=name, value=code) for name, code in autocomplete_languages(current)]


async def user_language_autocomplete(
    interaction: discord.Interaction, current: str
) -> list[app_commands.Choice[str]]:
    del interaction
    return [
        app_commands.Choice(name=name, value=code)
        for name, code in autocomplete_languages(current, include_discord=True)
    ]


async def source_language_autocomplete(
    interaction: discord.Interaction, current: str
) -> list[app_commands.Choice[str]]:
    del interaction
    choices = autocomplete_languages(current, limit=24)
    auto_matches = not current or "auto".startswith(current.lower()) or current.lower() in "automatic detection"
    result = [app_commands.Choice(name="Automatic detection", value="auto")] if auto_matches else []
    result.extend(app_commands.Choice(name=name, value=code) for name, code in choices[: 25 - len(result)])
    return result


def translation_embeds(result: TranslationResult, *, title_prefix: str = "Translation") -> list[discord.Embed]:
    safe = sanitize_for_embed(result.translated)
    pieces = chunk_text(safe, 3900)
    source_name = language_name(result.source)
    target_name = language_name(result.target)
    suffix = " • auto-detected" if result.detected else ""
    cache = " • cache" if result.cache_hit else ""
    embeds: list[discord.Embed] = []
    for index, piece in enumerate(pieces, start=1):
        title = f"{title_prefix}: {source_name} → {target_name}"
        if len(pieces) > 1:
            title += f" ({index}/{len(pieces)})"
        embed = discord.Embed(title=title, description=piece)
        embed.set_footer(text=f"{result.source} → {result.target}{suffix}{cache} • {result.engine}")
        embeds.append(embed)
    return embeds


def parse_targets(value: str) -> tuple[str, ...]:
    targets: list[str] = []
    for item in value.split(","):
        code = normalize_language(item)
        if code and code != "auto" and code not in targets:
            targets.append(code)
    if not targets:
        raise ValueError("Provide at least one valid target language, e.g. `es` or `es,fr,de`.")
    if len(targets) > 5:
        raise ValueError("A passive channel can target at most 5 languages to prevent message spam.")
    return tuple(targets)
