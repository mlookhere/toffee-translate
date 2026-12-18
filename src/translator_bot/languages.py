from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class LanguageInfo:
    code: str
    name: str
    aliases: tuple[str, ...] = ()


# Canonical language codes used by the bot. For three Argos-specific variants we keep
# the Argos code as canonical and map to M2M100 when the fallback engine is used:
#   nb -> no (Norwegian), pb -> pt (Brazilian Portuguese), zt -> zh (Traditional Chinese)
#
# M2M100 itself supports 100 languages. The list below gives friendly names for the
# complete model language set plus Argos' regional variants.
LANGUAGES: tuple[LanguageInfo, ...] = (
    LanguageInfo("af", "Afrikaans"),
    LanguageInfo("am", "Amharic"),
    LanguageInfo("ar", "Arabic"),
    LanguageInfo("ast", "Asturian"),
    LanguageInfo("az", "Azerbaijani"),
    LanguageInfo("ba", "Bashkir"),
    LanguageInfo("be", "Belarusian"),
    LanguageInfo("bg", "Bulgarian"),
    LanguageInfo("bn", "Bengali", ("Bangla",)),
    LanguageInfo("br", "Breton"),
    LanguageInfo("bs", "Bosnian"),
    LanguageInfo("ca", "Catalan"),
    LanguageInfo("ceb", "Cebuano"),
    LanguageInfo("cs", "Czech"),
    LanguageInfo("cy", "Welsh"),
    LanguageInfo("da", "Danish"),
    LanguageInfo("de", "German", ("deu", "ger")),
    LanguageInfo("el", "Greek"),
    LanguageInfo("en", "English", ("eng", "en-us", "en-gb")),
    LanguageInfo("eo", "Esperanto"),
    LanguageInfo("es", "Spanish", ("spa", "es-es", "es-419", "latin american spanish", "latam spanish")),
    LanguageInfo("et", "Estonian"),
    LanguageInfo("eu", "Basque"),
    LanguageInfo("fa", "Persian", ("Farsi",)),
    LanguageInfo("ff", "Fulah", ("Fula",)),
    LanguageInfo("fi", "Finnish"),
    LanguageInfo("fr", "French", ("fra", "fre")),
    LanguageInfo("fy", "Western Frisian", ("Frisian",)),
    LanguageInfo("ga", "Irish"),
    LanguageInfo("gd", "Scottish Gaelic", ("Gaelic",)),
    LanguageInfo("gl", "Galician"),
    LanguageInfo("gu", "Gujarati"),
    LanguageInfo("ha", "Hausa"),
    LanguageInfo("he", "Hebrew", ("iw",)),
    LanguageInfo("hi", "Hindi"),
    LanguageInfo("hr", "Croatian"),
    LanguageInfo("ht", "Haitian Creole", ("Haitian",)),
    LanguageInfo("hu", "Hungarian"),
    LanguageInfo("hy", "Armenian"),
    LanguageInfo("id", "Indonesian", ("in",)),
    LanguageInfo("ig", "Igbo"),
    LanguageInfo("ilo", "Ilocano"),
    LanguageInfo("is", "Icelandic"),
    LanguageInfo("it", "Italian"),
    LanguageInfo("ja", "Japanese", ("jp",)),
    LanguageInfo("jv", "Javanese"),
    LanguageInfo("ka", "Georgian"),
    LanguageInfo("kk", "Kazakh"),
    LanguageInfo("km", "Khmer", ("Cambodian",)),
    LanguageInfo("kn", "Kannada"),
    LanguageInfo("ko", "Korean", ("kr",)),
    LanguageInfo("lb", "Luxembourgish"),
    LanguageInfo("lg", "Ganda", ("Luganda",)),
    LanguageInfo("ln", "Lingala"),
    LanguageInfo("lo", "Lao", ("Laotian",)),
    LanguageInfo("lt", "Lithuanian"),
    LanguageInfo("lv", "Latvian"),
    LanguageInfo("mg", "Malagasy"),
    LanguageInfo("mk", "Macedonian"),
    LanguageInfo("ml", "Malayalam"),
    LanguageInfo("mn", "Mongolian"),
    LanguageInfo("mr", "Marathi"),
    LanguageInfo("ms", "Malay"),
    LanguageInfo("my", "Burmese", ("Myanmar",)),
    LanguageInfo("nb", "Norwegian", ("no", "norwegian bokmal", "bokmal")),
    LanguageInfo("ne", "Nepali", ("Nepalese",)),
    LanguageInfo("nl", "Dutch"),
    LanguageInfo("ns", "Northern Sotho", ("Sepedi",)),
    LanguageInfo("oc", "Occitan"),
    LanguageInfo("or", "Odia", ("Oriya",)),
    LanguageInfo("pa", "Punjabi", ("Panjabi",)),
    LanguageInfo("pb", "Portuguese (Brazil)", ("brazilian portuguese", "pt-br", "br")),
    LanguageInfo("pl", "Polish"),
    LanguageInfo("ps", "Pashto", ("Pushto",)),
    LanguageInfo("pt", "Portuguese", ("pt-pt", "european portuguese")),
    LanguageInfo("ro", "Romanian"),
    LanguageInfo("ru", "Russian"),
    LanguageInfo("sd", "Sindhi"),
    LanguageInfo("si", "Sinhala", ("Sinhalese",)),
    LanguageInfo("sk", "Slovak"),
    LanguageInfo("sl", "Slovenian"),
    LanguageInfo("so", "Somali"),
    LanguageInfo("sq", "Albanian"),
    LanguageInfo("sr", "Serbian"),
    LanguageInfo("ss", "Swati", ("Swazi",)),
    LanguageInfo("su", "Sundanese"),
    LanguageInfo("sv", "Swedish", ("sv-se",)),
    LanguageInfo("sw", "Swahili"),
    LanguageInfo("ta", "Tamil"),
    LanguageInfo("th", "Thai"),
    LanguageInfo("tl", "Tagalog", ("Filipino",)),
    LanguageInfo("tn", "Tswana", ("Setswana",)),
    LanguageInfo("tr", "Turkish"),
    LanguageInfo("uk", "Ukrainian", ("ua",)),
    LanguageInfo("ur", "Urdu"),
    LanguageInfo("uz", "Uzbek"),
    LanguageInfo("vi", "Vietnamese"),
    LanguageInfo("wo", "Wolof"),
    LanguageInfo("xh", "Xhosa"),
    LanguageInfo("yi", "Yiddish"),
    LanguageInfo("yo", "Yoruba"),
    LanguageInfo("zh", "Chinese (Simplified)", ("chinese", "mandarin", "simplified chinese", "zh-cn", "cn")),
    LanguageInfo("zt", "Chinese (Traditional)", ("traditional chinese", "zh-tw", "tw")),
    LanguageInfo("zu", "Zulu"),
)

# Right-click mirror setup shows 24 common targets plus a “More languages” option.
# Discord static select menus allow at most 25 options, so every other supported
# language is exposed through alphabetized follow-up pages.
MIRROR_COMMON_LANGUAGE_CODES: tuple[str, ...] = (
    "en", "es", "fr", "de", "it", "pt", "pb", "ru", "uk", "pl", "nl", "sv",
    "nb", "da", "fi", "el", "tr", "ar", "he", "hi", "zh", "zt", "ja", "ko",
)


def mirror_language_pages(page_size: int = 25) -> list[tuple[LanguageInfo, ...]]:
    """Return non-common mirror targets in alphabetized Discord-safe pages."""
    if page_size < 1 or page_size > 25:
        raise ValueError("page_size must be between 1 and 25")
    common = set(MIRROR_COMMON_LANGUAGE_CODES)
    remaining = sorted((lang for lang in LANGUAGES if lang.code not in common), key=lambda item: item.name.casefold())
    return [tuple(remaining[i:i + page_size]) for i in range(0, len(remaining), page_size)]

_BY_CODE = {lang.code: lang for lang in LANGUAGES}
KNOWN_LANGUAGE_CODES: frozenset[str] = frozenset(_BY_CODE)
_ALIAS_TO_CODE: dict[str, str] = {}
for lang in LANGUAGES:
    _ALIAS_TO_CODE[lang.code.lower()] = lang.code
    _ALIAS_TO_CODE[lang.name.lower()] = lang.code
    for alias in lang.aliases:
        _ALIAS_TO_CODE[alias.lower()] = lang.code

# The exact M2M100 model language set from Hugging Face Transformers.
M2M100_SUPPORTED: frozenset[str] = frozenset(
    {
        "af", "am", "ar", "ast", "az", "ba", "be", "bg", "bn", "br", "bs", "ca", "ceb", "cs", "cy",
        "da", "de", "el", "en", "es", "et", "fa", "ff", "fi", "fr", "fy", "ga", "gd", "gl", "gu", "ha",
        "he", "hi", "hr", "ht", "hu", "hy", "id", "ig", "ilo", "is", "it", "ja", "jv", "ka", "kk", "km",
        "kn", "ko", "lb", "lg", "ln", "lo", "lt", "lv", "mg", "mk", "ml", "mn", "mr", "ms", "my", "ne",
        "nl", "no", "ns", "oc", "or", "pa", "pl", "ps", "pt", "ro", "ru", "sd", "si", "sk", "sl", "so",
        "sq", "sr", "ss", "su", "sv", "sw", "ta", "th", "tl", "tn", "tr", "uk", "ur", "uz", "vi", "wo",
        "xh", "yi", "yo", "zh", "zu",
    }
)

# Current Argos package-index languages that have both directions to/from English.
# The engine still discovers packages dynamically; this set is used only for UI/coverage hints.
ARGOS_HUB_SUPPORTED: frozenset[str] = frozenset(
    {
        "sq", "ar", "az", "eu", "bn", "bg", "ca", "zt", "zh", "cs", "da", "nl", "eo", "et", "fi", "fr",
        "gl", "de", "el", "he", "hi", "hu", "id", "ga", "it", "ja", "ko", "ky", "lv", "lt", "ms", "nb",
        "fa", "pl", "pb", "pt", "ro", "ru", "sk", "sl", "es", "sw", "sv", "tl", "th", "tr", "uk", "ur", "vi",
        "en",
    }
)

# Discord's current client locale values mapped to the best translation target.
# Regional variants use Argos' dedicated models where one exists.
DISCORD_LOCALE_TO_LANGUAGE: dict[str, str] = {
    "id": "id",
    "da": "da",
    "de": "de",
    "en-gb": "en",
    "en-us": "en",
    "es-es": "es",
    "es-419": "es",
    "fr": "fr",
    "hr": "hr",
    "it": "it",
    "lt": "lt",
    "hu": "hu",
    "nl": "nl",
    "no": "nb",
    "pl": "pl",
    "pt-br": "pb",
    "ro": "ro",
    "fi": "fi",
    "sv-se": "sv",
    "vi": "vi",
    "tr": "tr",
    "cs": "cs",
    "el": "el",
    "bg": "bg",
    "ru": "ru",
    "uk": "uk",
    "hi": "hi",
    "th": "th",
    "zh-cn": "zh",
    "ja": "ja",
    "zh-tw": "zt",
    "ko": "ko",
}

FLAG_TO_LANGUAGE: dict[str, str] = {
    "🇺🇸": "en", "🇬🇧": "en", "🇨🇦": "en", "🇦🇺": "en",
    "🇪🇸": "es", "🇲🇽": "es", "🇦🇷": "es",
    "🇫🇷": "fr", "🇩🇪": "de", "🇦🇹": "de",
    "🇮🇹": "it", "🇵🇹": "pt", "🇧🇷": "pb",
    "🇷🇺": "ru", "🇺🇦": "uk", "🇵🇱": "pl", "🇳🇱": "nl",
    "🇹🇷": "tr", "🇸🇦": "ar", "🇦🇪": "ar", "🇮🇱": "he",
    "🇨🇳": "zh", "🇹🇼": "zt", "🇯🇵": "ja", "🇰🇷": "ko",
    "🇮🇳": "hi", "🇮🇩": "id", "🇻🇳": "vi", "🇸🇪": "sv",
    "🇩🇰": "da", "🇫🇮": "fi", "🇳🇴": "nb", "🇬🇷": "el",
    "🇨🇿": "cs", "🇭🇺": "hu", "🇷🇴": "ro", "🇧🇬": "bg",
    "🇭🇷": "hr", "🇷🇸": "sr", "🇵🇰": "ur", "🇧🇩": "bn",
}


def normalize_language(value: str | None) -> str | None:
    if value is None:
        return None
    raw = value.strip().lower().replace("_", "-")
    if not raw:
        return None
    if raw == "auto":
        return "auto"
    return _ALIAS_TO_CODE.get(raw, raw if 2 <= len(raw) <= 5 else None)


def supported_language(value: str | None) -> str | None:
    code = normalize_language(value)
    if not code or code == "auto":
        return None
    return code if code in KNOWN_LANGUAGE_CODES else None


def language_name(code: str | None) -> str:
    if not code:
        return "Unknown"
    if code == "discord":
        return "Discord client language"
    return _BY_CODE.get(code, LanguageInfo(code, code.upper())).name


def language_from_discord_locale(locale: Any, fallback: str = "en") -> str:
    """Convert discord.Interaction.locale (or a raw locale string) to a bot language code."""
    raw = getattr(locale, "value", locale)
    value = str(raw or "").strip().lower().replace("_", "-")
    if not value:
        return fallback
    mapped = DISCORD_LOCALE_TO_LANGUAGE.get(value)
    if mapped:
        return mapped

    # Future-proof for new Discord locales that use a language-region form.
    primary = value.split("-", 1)[0]
    normalized = normalize_language(primary)
    if normalized and normalized != "auto":
        return normalized
    return fallback


def resolve_user_target(preference: str | None, discord_locale: Any, fallback: str = "en") -> str:
    """Resolve a stored preference. 'discord' means use the invoking client's selected locale."""
    pref = (preference or "discord").strip().lower()
    if pref in {"discord", "client", "locale", "localized", "default"}:
        return language_from_discord_locale(discord_locale, fallback=fallback)
    normalized = normalize_language(pref)
    if normalized and normalized != "auto":
        return normalized
    return language_from_discord_locale(discord_locale, fallback=fallback)


def m2m100_code(code: str | None) -> str | None:
    normalized = normalize_language(code)
    if not normalized or normalized == "auto":
        return None
    mapped = {"nb": "no", "pb": "pt", "zt": "zh"}.get(normalized, normalized)
    return mapped if mapped in M2M100_SUPPORTED else None


def autocomplete_languages(current: str, limit: int = 25, *, include_discord: bool = False) -> list[tuple[str, str]]:
    q = current.strip().lower()
    ranked: list[tuple[int, str, str]] = []

    if include_discord:
        discord_terms = ("discord", "client", "locale", "automatic", "localized")
        if not q or any(term.startswith(q) or q in term for term in discord_terms):
            score = 0 if q and any(term.startswith(q) for term in discord_terms) else 2
            ranked.append((score, "Use my Discord client language", "discord"))

    for lang in LANGUAGES:
        hay = (lang.code.lower(), lang.name.lower(), *(a.lower() for a in lang.aliases))
        if not q:
            score = 2
        elif any(item.startswith(q) for item in hay):
            score = 0
        elif any(q in item for item in hay):
            score = 1
        else:
            continue
        ranked.append((score, lang.name, lang.code))
    ranked.sort(key=lambda item: (item[0], item[1]))
    return [(f"{name} ({code})" if code != "discord" else name, code) for _, name, code in ranked[:limit]]
