"""Change-type rules (§5.4).

Cues are checked on the title first (confidence 0.80), then on the first 1,500 characters of text
(0.60), in the §5.4 order — extension, withdrawal, clarification, amendment — and the first hit wins.
Nothing hit means ``new``; finding F049: that is a *default*, not evidence, so it carries confidence 0.30
and any model verdict of ≥ 0.50 beats it. A master direction or master circular is a new document by
definition and is recorded at 0.80.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_F = re.IGNORECASE

_CUES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "extension",
        re.compile(
            r"extension\s+of\s+(?:timeline|time|deadline|date|implementation)|extended\s+(?:till|to|up\s+to)"
            r"|deferral|deferred|additional\s+time",
            _F,
        ),
    ),
    ("withdrawal", re.compile(r"withdrawal|withdrawn|rescind|rescinded|repeal|stands?\s+withdrawn|discontinu", _F)),
    ("clarification", re.compile(r"clarification|clarif|frequently\s+asked\s+questions|\bfaqs?\b", _F)),
    (
        "amendment",
        re.compile(
            r"amendment|amended|modification|partial\s+modification|addendum|revised|review\s+of|substitut"
            r"|in\s+supersession\s+of",
            _F,
        ),
    ),
)
TITLE_CONFIDENCE = 0.80
TEXT_CONFIDENCE = 0.60
DEFAULT_CONFIDENCE = 0.30
TEXT_WINDOW = 1500
#: A modifier has to point at something (§5.4's closing rule).
MODIFIERS = frozenset({"amendment", "extension", "withdrawal", "clarification"})


@dataclass(frozen=True)
class ChangeTypeResult:
    change_type: str
    confidence: float
    cue: str | None = None


def _first(target: str) -> tuple[str, str] | None:
    for kind, pattern in _CUES:
        m = pattern.search(target)
        if m:
            return kind, m.group(0)
    return None


def extract_change_type(title: str, text: str, *, doc_kind: str | None = None) -> ChangeTypeResult:
    hit = _first(title)
    if hit:
        return ChangeTypeResult(hit[0], TITLE_CONFIDENCE, hit[1])
    if doc_kind in {"master_direction", "master_circular"}:
        # §5.4 row 5: a master document is new; its body mentions "revised" / "review of" all the time.
        return ChangeTypeResult("new", TITLE_CONFIDENCE, "master document")
    hit = _first(text[:TEXT_WINDOW])
    if hit:
        return ChangeTypeResult(hit[0], TEXT_CONFIDENCE, hit[1])
    return ChangeTypeResult("new", DEFAULT_CONFIDENCE)
