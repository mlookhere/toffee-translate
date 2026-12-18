from __future__ import annotations

from dataclasses import dataclass
import re
import unicodedata

from .text_utils import PROTECTED_RE


@dataclass(frozen=True, slots=True)
class RoomSourceResolution:
    """How a translation-room message's source language was resolved."""

    language: str
    method: str
    confidence: float | None = None
    margin: float | None = None


# These Unicode scripts are sufficiently distinctive for a strong fallback when
# statistical detection cannot classify a tiny chat message. Ambiguous scripts
# (Cyrillic, Arabic, Devanagari, Hebrew, Han/CJK) are intentionally excluded
# because several supported languages share them.
_STRONG_SCRIPT_RANGES: tuple[tuple[int, int, str], ...] = (
    (0x0370, 0x03FF, "el"),   # Greek
    (0x0530, 0x058F, "hy"),   # Armenian
    (0x10A0, 0x10FF, "ka"),   # Georgian
    (0x0980, 0x09FF, "bn"),   # Bengali
    (0x0A00, 0x0A7F, "pa"),   # Gurmukhi / Punjabi
    (0x0A80, 0x0AFF, "gu"),   # Gujarati
    (0x0B80, 0x0BFF, "ta"),   # Tamil
    (0x0C80, 0x0CFF, "kn"),   # Kannada
    (0x0D00, 0x0D7F, "ml"),   # Malayalam
    (0x0D80, 0x0DFF, "si"),   # Sinhala
    (0x0E00, 0x0E7F, "th"),   # Thai
    (0x0E80, 0x0EFF, "lo"),   # Lao
    (0x1000, 0x109F, "my"),   # Myanmar
    (0x1780, 0x17FF, "km"),   # Khmer
    (0x3040, 0x309F, "ja"),   # Hiragana
    (0x30A0, 0x30FF, "ja"),   # Katakana
    (0xAC00, 0xD7AF, "ko"),   # Hangul syllables
    (0x1100, 0x11FF, "ko"),   # Hangul Jamo
    (0x3130, 0x318F, "ko"),   # Hangul Compatibility Jamo
    (0x1200, 0x137F, "am"),   # Ethiopic; Amharic is the supported M2M target here
)

_WORD_RE = re.compile(r"[^\W\d_]+", re.UNICODE)
_CHAT_NOISE_TOKENS = frozenset(
    {
        "lol", "lmao", "lmfao", "rofl", "bruh", "bro", "gg", "wp", "omg",
        "wtf", "idk", "imo", "imho", "tbh", "ngl", "afk", "brb", "thx",
        "ty", "np", "k", "ok", "okay", "yep", "yup", "nah",
    }
)
_LAUGHTER_RE = re.compile(r"^(?:a?h[aei]){2,}h?$", re.IGNORECASE)


def natural_language_text(text: str) -> str:
    """Strip Discord/code/URL tokens before language-signal heuristics."""
    return PROTECTED_RE.sub(" ", text or "").strip()



def is_ambiguous_chat_noise(text: str) -> bool:
    """Identify low-information Latin chat where language ID is not meaningful."""
    natural = natural_language_text(text).casefold().strip()
    # Ignore surrounding punctuation while keeping alphabetic content intact.
    compact = "".join(ch for ch in natural if ch.isalpha())
    if not compact or any(ord(ch) > 127 for ch in compact):
        return False
    if compact in _CHAT_NOISE_TOKENS:
        return True
    return bool(_LAUGHTER_RE.fullmatch(compact))

def text_signal_stats(text: str) -> tuple[int, int, bool]:
    """Return (alphabetic characters, word count, contains non-Latin letters)."""
    natural = natural_language_text(text)
    alpha_chars = [ch for ch in natural if ch.isalpha()]
    words = _WORD_RE.findall(natural)
    has_non_latin = False
    for ch in alpha_chars:
        name = unicodedata.name(ch, "")
        if "LATIN" not in name:
            has_non_latin = True
            break
    return len(alpha_chars), len(words), has_non_latin


def strong_script_language(text: str) -> str | None:
    """Return a language only when a distinctive Unicode script is present.

    If multiple distinctive scripts appear, return None and let the statistical
    detector/fallback logic handle the mixed message rather than guessing.
    """
    natural = natural_language_text(text)
    matches: set[str] = set()
    for ch in natural:
        if not ch.isalpha():
            continue
        cp = ord(ch)
        for start, end, language in _STRONG_SCRIPT_RANGES:
            if start <= cp <= end:
                matches.add(language)
                break
    return next(iter(matches)) if len(matches) == 1 else None


def confidence_guess_is_reliable(
    text: str,
    confidence: float,
    margin: float,
) -> bool:
    """Conservative fallback acceptance for Lingua confidence values.

    Strict Lingua detection is used first. This function is only for cases where
    minimum-relative-distance detection returned None. It intentionally rejects
    tiny Latin slang such as "lol"/"hahahaha" so the room's configured display
    language can be used as a safe conversational fallback.
    """
    letters, words, has_non_latin = text_signal_stats(text)
    if letters < 4:
        return False

    # Shared non-Latin scripts (Arabic/Cyrillic/Devanagari/Hebrew/Han) still carry
    # useful signal even if strict detection was just below its threshold.
    if has_non_latin:
        return letters >= 4 and confidence >= 0.55 and margin >= 0.18

    # Latin-script languages are much easier to confuse on chat slang and names.
    if letters >= 20:
        return confidence >= 0.55 and margin >= 0.20
    if letters >= 10 and words >= 2:
        return confidence >= 0.68 and margin >= 0.28
    if letters >= 7 and words >= 2:
        return confidence >= 0.82 and margin >= 0.38
    return False
