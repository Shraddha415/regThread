"""Language detection (§2.3, §4.3: "Language detection drops Hindi").

`langdetect` is non-deterministic unless seeded (finding F070), so the seed is fixed at import. A
Devanagari-ratio check runs first: it is exact for Hindi, needs no model, and stops a table-heavy English
page from being misread. Only ``hi`` is dropped; any other detected language is recorded but kept, because
the §4.3 rule is about Hindi twins of English circulars and a false "non-English" verdict would silently
discard a real regulation.
"""

from __future__ import annotations

from langdetect import DetectorFactory
from langdetect import detect as _detect
from langdetect.lang_detect_exception import LangDetectException

DetectorFactory.seed = 0

SAMPLE_CHARS = 2000
#: Below this many letters there is not enough text to say anything.
MIN_LETTERS = 40
DEVANAGARI_SHARE = 0.3


def detect_language(text: str) -> str | None:
    """ISO 639-1 code of the dominant language of the first 2,000 characters, or ``None``."""
    sample = text[:SAMPLE_CHARS]
    letters = [c for c in sample if c.isalpha()]
    if len(letters) < MIN_LETTERS:
        return None
    devanagari = sum(1 for c in letters if "ऀ" <= c <= "ॿ")
    if devanagari / len(letters) >= DEVANAGARI_SHARE:
        return "hi"
    try:
        return str(_detect(sample))
    except LangDetectException:
        return None


def is_dropped(language: str | None) -> bool:
    """§2.2: the parse stage drops Hindi."""
    return language == "hi"
