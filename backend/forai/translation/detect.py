"""Which writing systems a text uses, counted - and a language only where the script
settles it.

Deterministic and model-free. Latin, Cyrillic, Arabic or Han letters do not say which
language a text is in, so for those the language is reported as undetermined; a model's
guess of the language is a separate thing and is shown as a guess.
"""

from __future__ import annotations

import unicodedata
from functools import lru_cache
from typing import Any

DETECTOR_VERSION = "1"

# The first word of a letter's Unicode name is its script for every script named here.
_SCRIPTS = {
    "LATIN": "Latin", "CYRILLIC": "Cyrillic", "GREEK": "Greek", "ARABIC": "Arabic",
    "HEBREW": "Hebrew", "CJK": "Han", "HIRAGANA": "Hiragana", "KATAKANA": "Katakana",
    "HANGUL": "Hangul", "THAI": "Thai", "DEVANAGARI": "Devanagari", "BENGALI": "Bengali",
    "TAMIL": "Tamil", "TELUGU": "Telugu", "GUJARATI": "Gujarati", "GURMUKHI": "Gurmukhi",
    "KANNADA": "Kannada", "MALAYALAM": "Malayalam", "SINHALA": "Sinhala", "LAO": "Lao",
    "TIBETAN": "Tibetan", "MYANMAR": "Myanmar", "KHMER": "Khmer", "GEORGIAN": "Georgian",
    "ARMENIAN": "Armenian", "ETHIOPIC": "Ethiopic", "MONGOLIAN": "Mongolian", "SYRIAC": "Syriac",
    "THAANA": "Thaana",
}
# Scripts used, in practice, for one language. Everything else stays undetermined.
_LANGUAGE_OF = {"Hiragana": "Japanese", "Katakana": "Japanese", "Hangul": "Korean", "Thai": "Thai",
                "Greek": "Greek", "Georgian": "Georgian", "Armenian": "Armenian", "Khmer": "Khmer",
                "Lao": "Lao", "Sinhala": "Sinhala", "Thaana": "Dhivehi"}
MAX_CHARS = 20_000  # characters of a text that are looked at


@lru_cache(maxsize=8192)
def _script(ch: str) -> str:
    if not ch.isalpha():
        return ""
    try:
        name = unicodedata.name(ch)
    except ValueError:
        return "Other"
    first = name.split(" ", 1)[0]
    if first in ("HALFWIDTH", "FULLWIDTH"):
        first = name.split(" ")[1]
    return _SCRIPTS.get(first, "Other")


def detect(text: str) -> dict[str, Any]:
    """Letters counted by script, most frequent first, and the language where the script
    decides it. ``language`` is "" when it does not - which is the usual case."""
    counts: dict[str, int] = {}
    for ch in text[:MAX_CHARS]:
        script = _script(ch)
        if script:
            counts[script] = counts.get(script, 0) + 1
    letters = sum(counts.values())
    scripts = [{"script": name, "letters": n}
               for name, n in sorted(counts.items(), key=lambda item: (-item[1], item[0]))]
    language, basis = "", "no letters" if not letters else "the script does not determine the language"
    kana = counts.get("Hiragana", 0) + counts.get("Katakana", 0)
    if kana and (kana + counts.get("Han", 0)) * 2 > letters:
        # Japanese is written with kana beside Han characters, so the two are counted
        # together - but a single kana in other text (an emoticon) settles nothing.
        language, basis = "Japanese", "kana are used for Japanese"
    elif letters:
        main = scripts[0]["script"]
        if main in _LANGUAGE_OF and counts[main] * 2 > letters:
            language, basis = _LANGUAGE_OF[main], f"{main} script is used for {_LANGUAGE_OF[main]}"
    return {"letters": letters, "scripts": scripts, "language": language, "language_basis": basis,
            "examined_chars": min(len(text), MAX_CHARS), "truncated": len(text) > MAX_CHARS,
            "detector_version": DETECTOR_VERSION}
