"""Effective-date rules (§5.2) — and the date helper the other rule modules share.

Two-phase, as finding F039 requires: §5.2 as written stops at the first rule that fires, which makes rule
5 (*phased*, "≥ 2 distinct dates matched by rules 2-3") unreachable. So every rule 1-4 match is collected
with its span first, and only then classified: ≥ 2 distinct dates (or a phased phrase) → ``phased``;
otherwise the highest-priority single match wins with its own confidence.

Dates are parsed with `dateparser` exactly as §5.2 configures it (``DMY``, Asia/Kolkata, first of the
month) and kept only inside ``published - 730 d … published + 1825 d``. Anything inside a citation
phrase (``… dated <date>``) is blanked out before searching, so "Circular dated 11 December 2025" is
never read as an effective date.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from typing import Any

import dateparser

_MONTH = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|"
    r"Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
)
#: Any date spelling seen in RBI / SEBI / NPCI documents.
DATE = (
    rf"(?:\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH}\.?,?\s+\d{{4}}"  # 1st April 2026 / 1 April, 2026
    rf"|{_MONTH}\.?\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}"  # April 1, 2026
    rf"|(?<![\w/.-])\d{{1,2}}[./-]\d{{1,2}}[./-](?:\d{{4}}|\d{{2}})(?![\d/-])"  # 01.04.2026, 1/4/26; not 14.01.001
    rf"|{_MONTH}\.?,?\s+\d{{4}})"  # April 2026 -> the 1st
)
_FLAGS = re.IGNORECASE

_CITATION_DATE = re.compile(rf"\b(?:dated|dt\.?)\s+{DATE}", _FLAGS)

_IMMEDIATE = re.compile(
    r"with\s+immediate\s+effect|effective\s+immediately|shall\s+come\s+into\s+(?:force|effect)\s+immediately"
    r"|from\s+the\s+date\s+of\s+(?:this|the)\s+circular|from\s+the\s+date\s+of\s+(?:issue|issuance)",
    _FLAGS,
)
_EXPLICIT = re.compile(
    r"(?:with\s+effect\s+from|w\.e\.f\.?|effective\s+from|applicable\s+from"
    r"|shall\s+(?:come|be)\s+into\s+(?:force|effect)\s+(?:on|from|with\s+effect\s+from)"
    r"|come\s+into\s+(?:force|effect)\s+on|effective(?:\s+date)?(?:\s+on)?)"
    rf"\s*:?\s+(?:the\s+)?(?:date\s+of\s+)?(?P<d>{DATE})",
    _FLAGS,
)
_DEADLINE = re.compile(
    rf"(?:on\s+or\s+before|not\s+later\s+than|latest\s+by|no\s+later\s+than|\bby)\s+(?:the\s+)?(?P<d>{DATE})", _FLAGS
)
_NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "nine": 9, "ten": 10, "twelve": 12}
#: "N months from the date of issue" is as relative as "within N months ...": the lead word is optional (review §5.2).
_RELATIVE = re.compile(
    r"(?:(?:within|after)\s+)?(?P<n>\d+|" + "|".join(_NUMBER_WORDS) + r")\s+(?P<unit>days?|weeks?|months?)\s+"
    r"(?:from|of)\s+(?:the\s+date\s+of\s+(?:this\s+circular|issue|issuance)|its\s+(?:issue|issuance))",
    _FLAGS,
)
_PHASED = re.compile(r"in\s+a\s+phased\s+manner|\bphase[\s-]*(?:I{1,3}|[1-3])\b", _FLAGS)

#: §5.2 rule 6.
NOT_APPLICABLE_KINDS = frozenset({"press_release", "exchange_filing", "company_pr", "article", "post", "order"})

_SETTINGS: dict[str, Any] = {
    "DATE_ORDER": "DMY",
    "TIMEZONE": "Asia/Kolkata",
    "RETURN_AS_TIMEZONE_AWARE": False,
    "PREFER_DAY_OF_MONTH": "first",
}


def parse_date(text: str) -> dt.date | None:
    """One date string → a date, or ``None``. Ordinals (``1st``) are stripped; `dateparser` does the rest."""
    cleaned = re.sub(r"(?<=\d)(?:st|nd|rd|th)\b", "", text.strip(), flags=_FLAGS)
    cleaned = re.sub(r"\bof\b", "", cleaned, flags=_FLAGS)
    if not cleaned:
        return None
    parsed = dateparser.parse(cleaned, languages=["en"], settings=_SETTINGS)
    return parsed.date() if parsed else None


def find_dates(text: str) -> list[tuple[dt.date, int, int]]:
    """Every parseable date in ``text`` with its span; used for headers and citation dates."""
    out = []
    for m in re.finditer(DATE, text, _FLAGS):
        d = parse_date(m.group(0))
        if d is not None:
            out.append((d, m.start(), m.end()))
    return out


@dataclass
class DateResult:
    kind: str  # an EffectiveDateKind value
    date: dt.date | None
    confidence: float
    entries: list[dict[str, Any]] = field(default_factory=list)
    alt: list[str] = field(default_factory=list)


def _blank_citations(text: str) -> str:
    """Replace every ``dated <DATE>`` with spaces of the same length (spans stay aligned)."""
    return _CITATION_DATE.sub(lambda m: " " * len(m.group(0)), text)


def _add_months(day: dt.date, months: int) -> dt.date:
    index = day.month - 1 + months
    year, month = day.year + index // 12, index % 12 + 1
    last = (dt.date(year + (month == 12), month % 12 + 1, 1) - dt.timedelta(days=1)).day
    return dt.date(year, month, min(day.day, last))


def _scope(text: str, start: int, end: int) -> str:
    return re.sub(r"\s+", " ", text[max(0, start - 40) : end + 40]).strip()


def extract_effective_date(text: str, *, published: dt.date, doc_kind: str | None) -> DateResult:
    body = _blank_citations(text)
    low, high = published - dt.timedelta(days=730), published + dt.timedelta(days=1825)

    def in_window(d: dt.date | None) -> dt.date | None:
        return d if d is not None and low <= d <= high else None

    entries: list[dict[str, Any]] = []
    dated: dict[dt.date, bool] = {}  # distinct dates from rules 2-3 -> is_deadline
    for rule, pattern, deadline in ((2, _EXPLICIT, False), (3, _DEADLINE, True)):
        for m in pattern.finditer(body):
            d = in_window(parse_date(m["d"]))
            if d is None:
                continue
            entries.append(
                {
                    "date": d.isoformat(),
                    "rule": rule,
                    "is_deadline": deadline,
                    "scope": _scope(body, m.start(), m.end()),
                }
            )
            dated.setdefault(d, deadline)
    relative = _RELATIVE.search(body)
    # "within three months from the date of this circular" contains rule 1's "from the date of this
    # circular"; the relative phrase is the more specific reading, so it is removed before rule 1 looks.
    without_relative = (
        body[: relative.start()] + " " * len(relative.group(0)) + body[relative.end() :] if relative else body
    )
    immediate = _IMMEDIATE.search(without_relative)
    phased_phrase = _PHASED.search(body)

    if len(dated) >= 2 or (phased_phrase and (dated or not immediate)):
        first = min(dated) if dated else None
        return DateResult("phased", first, 0.60, entries, alt=[d.isoformat() for d in sorted(dated)])
    if immediate:
        entries.insert(0, {"date": published.isoformat(), "rule": 1, "is_deadline": False, "scope": immediate.group(0)})
        return DateResult("immediate", published, 0.95, entries)
    explicit = [e for e in entries if e["rule"] == 2]
    if explicit:
        return DateResult("explicit", dt.date.fromisoformat(explicit[0]["date"]), 0.90, entries)
    if entries:  # rule 3 only
        return DateResult("explicit", dt.date.fromisoformat(entries[0]["date"]), 0.75, entries)
    if relative:
        raw_n = relative["n"].lower()
        n = int(raw_n) if raw_n.isdigit() else _NUMBER_WORDS[raw_n]
        unit = relative["unit"].lower()
        if unit.startswith("day"):
            target = published + dt.timedelta(days=n)
        elif unit.startswith("week"):
            target = published + dt.timedelta(weeks=n)
        else:
            target = _add_months(published, n)
        rel = [{"date": target.isoformat(), "rule": 4, "is_deadline": False, "scope": relative.group(0)}]
        return DateResult("relative", target, 0.70, rel)
    if doc_kind in NOT_APPLICABLE_KINDS:
        return DateResult("not_applicable", None, 0.90)
    return DateResult("unknown", None, 0.20)
