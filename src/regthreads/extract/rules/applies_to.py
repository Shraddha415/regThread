"""Applies-to rules (§5.3): who a document is addressed to.

Pure functions over text and a vocabulary; **no database** (finding F052). The `pg_trgm` fallback of
step 4 arrives as an injected callable (`trigram`), which the rules runner backs with a repo query.

The addressee block is the text between ``To,`` and ``Dear``/``Madam``/``Sir``. RBI's feed text has no
``To,`` line — its header is ``reference / department / date / addressee / Madam-Sir`` — so, when there
is none, the block is taken to be the lines above the salutation and below the last date or reference
line (decision.md). The RBI index's *Meant For* cell, when present, is preferred over both (§4.3).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field

from regthreads.extract.rules import refs
from regthreads.extract.rules.dates import DATE

_SALUTATION = re.compile(r"^\s*(?:dear|madam|sir|respected)\b", re.IGNORECASE)
_TO_LINE = re.compile(r"^\s*to\b[,\s]*(?P<rest>.*)$", re.IGNORECASE)
_DATE_LINE = re.compile(rf"^\s*(?:dated\s*:?\s*)?{DATE}\s*$", re.IGNORECASE)
_EXCLUSION = re.compile(r"\(\s*(?:excluding|except|other\s+than)\b(?P<what>[^)]*)\)", re.IGNORECASE)
_INCLUDING = re.compile(r"\(\s*including\b(?P<what>[^)]*)\)", re.IGNORECASE)
_SPLIT = re.compile(r"[\n/;,]|\s+and\s+|\s+&\s+", re.IGNORECASE)
_ALL_MEMBERS = re.compile(r"^(?:all\s+)?members?$")
#: How far down the document an addressee block may start (it is always in the letterhead).
MAX_BLOCK_SEARCH_LINES = 40
MAX_FALLBACK_BLOCK_LINES = 8
TRIGRAM_MIN = 0.85


@dataclass(frozen=True)
class Vocab:
    """The §4.6 vocabulary in the shape the matcher needs."""

    #: lowercased alias / label / code → entity code
    alias_to_code: dict[str, str]

    @classmethod
    def build(cls, entries: Iterable[tuple[str, str, Sequence[str]]]) -> Vocab:
        """``entries``: ``(code, label, aliases)``."""
        mapping: dict[str, str] = {}
        for code, label, aliases in entries:
            for name in (label, code, *aliases):
                mapping.setdefault(normalise_phrase(name), code)
        return cls(mapping)


@dataclass
class AppliesToResult:
    codes: list[str] = field(default_factory=list)
    exclusions: list[str] = field(default_factory=list)
    raw: str | None = None
    confidence: float = 0.10
    unmapped: list[str] = field(default_factory=list)
    #: "index" (RBI Meant For), "addressee" (To, … Dear), "header" (RBI feed shape) or None
    source: str | None = None


def normalise_phrase(phrase: str) -> str:
    """Lowercase, one dash style, no space around hyphens, no leading ``all``/``the``."""
    p = phrase.lower().replace("\u2013", "-").replace("\u2014", "-").replace("\xa0", " ")
    p = re.sub(r"\s*-\s*", "-", p)
    p = re.sub(r"\(s\)", "s", p)
    p = re.sub(r"[\s]+", " ", p).strip(" .:;,*")
    p = re.sub(r"^(?:all\s+the\s+|all\s+|the\s+)", "", p)
    return p.strip()


def locate_block(text: str) -> tuple[str | None, str | None]:
    """``(block, how)`` — the addressee block verbatim, or ``(None, None)`` (§5.3 step 1)."""
    lines = text.splitlines()[: MAX_BLOCK_SEARCH_LINES + MAX_FALLBACK_BLOCK_LINES]
    salutation = next((i for i, ln in enumerate(lines) if _SALUTATION.match(ln)), None)
    for i, line in enumerate(lines[:MAX_BLOCK_SEARCH_LINES]):
        m = _TO_LINE.match(line)
        # "To enable…" is prose; a real addressee line is "To" alone or "To," then the first addressee.
        if m and (line.strip().lower() in {"to", "to,"} or line.lower().lstrip().startswith("to,")):
            end = next((j for j in range(i + 1, len(lines)) if _SALUTATION.match(lines[j])), None)
            if end is None:
                continue
            block = "\n".join(([m["rest"]] if m["rest"].strip() else []) + lines[i + 1 : end]).strip()
            if block:
                return block, "addressee"
    if salutation is None:
        return None, None
    # RBI feed shape: walk up from the salutation until a date or a reference line.
    block_lines: list[str] = []
    for line in reversed(lines[:salutation]):
        stripped = line.strip()
        if not stripped:
            continue
        if _DATE_LINE.match(stripped) or refs.find_refs(stripped) or len(block_lines) >= MAX_FALLBACK_BLOCK_LINES:
            break
        block_lines.append(stripped)
    # An addressee line is a noun phrase; a sentence ending in a full stop is body text above a salutation.
    if not block_lines or any(line.endswith(".") for line in block_lines):
        return None, None
    return "\n".join(reversed(block_lines)).strip(), "header"


#: RBI's 2025-26 "Directions" have no addressee line: who they bind is the parenthesis of the title,
#: "Reserve Bank of India (Payments Banks - Classification, Valuation ...) Amendment Directions, 2026".
_TITLE_ENTITY = re.compile(
    r"^\s*Reserve\s+Bank\s+of\s+India\s*\(\s*(?P<who>[^)]*?)(?:\s+[-\u2013\u2014]\s*|[\u2013\u2014]\s*)",
    re.IGNORECASE,
)
TITLE_CONFIDENCE = 0.80

#: NPCI addressee blocks read "All Members, Unified Payment Interface": the product is context for
#: "All Members" (which maps through ``default_applies_to``), not a second addressee.
_PRODUCT_NAMES = frozenset(
    {"upi", "unified payment interface", "rupay", "imps", "nach", "aeps", "bbps", "bharat bill payment system", "netc"}
)


_PAREN = re.compile(r"\(([^)]*)\)")
_EXCLUDING = re.compile(r"\b(?:but\s+)?(?:excluding|except(?:ing)?|other\s+than)\b", re.IGNORECASE)


def _split_exclusions(block: str) -> tuple[str, str]:
    """Separate who is addressed from who is carved out. An exclusion clause can start anywhere inside a parenthesis
    ("(including SFBs and excluding RRBs)") or stand outside one ("... NBFCs, but excluding UCBs"); whatever precedes it
    in the parenthesis stays addressed (review §5.3: the old rule only saw a parenthesis *starting* with the word)."""
    excluded: list[str] = []

    def in_paren(m: re.Match[str]) -> str:
        inner = m.group(1)
        word = _EXCLUDING.search(inner)
        if not word:
            return m.group(0)
        excluded.append(inner[word.end() :])
        head = re.sub(r"\s+and\s*$", "", inner[: word.start()].strip(" ,;&"), flags=re.IGNORECASE).strip(" ,;")
        return f"({head})" if head else " "

    text = _PAREN.sub(in_paren, block)
    word = _EXCLUDING.search(text)
    if word:
        tail = text[word.end() :]
        end = re.search(r"[.;\n]", tail)
        excluded.append(tail[: end.start()] if end else tail)
        text = text[: word.start()] + (tail[end.start() :] if end else "")
    return text, " ; ".join(excluded)


def _parts(block: str) -> list[str]:
    block = _INCLUDING.sub(lambda m: f", {m['what']}", block)
    out = []
    for piece in _SPLIT.split(block):
        phrase = normalise_phrase(piece)
        if phrase and not _SALUTATION.match(phrase):
            out.append(phrase)
    return out


def _map(
    phrase: str,
    vocab: Vocab,
    trigram: Callable[[str], str | None] | None,
    default_all_members: Sequence[str],
) -> list[str] | None:
    """Codes for one phrase: exact alias, then longest alias contained in it, then trigram (§5.3 step 4)."""
    if _ALL_MEMBERS.match(phrase) and default_all_members:  # step 5: NPCI "All Members"
        return list(default_all_members)
    if phrase in vocab.alias_to_code:
        return [vocab.alias_to_code[phrase]]
    contained = [
        a for a in vocab.alias_to_code if len(a) >= 3 and re.search(rf"(?<![\w-]){re.escape(a)}(?![\w-])", phrase)
    ]
    if contained:
        return [vocab.alias_to_code[max(contained, key=len)]]
    if trigram is not None:
        code = trigram(phrase)
        if code:
            return [code]
    return None


def _from_title(
    title: str | None, vocab: Vocab, trigram: Callable[[str], str | None] | None
) -> AppliesToResult | None:
    m = _TITLE_ENTITY.match(title or "")
    if not m:
        return None
    phrase = normalise_phrase(m["who"])
    codes = _map(phrase, vocab, trigram, ())
    if not codes:
        return None
    return AppliesToResult(codes=codes, raw=f"(title) {m['who'].strip()}", confidence=TITLE_CONFIDENCE, source="title")


def extract_applies_to(
    text: str,
    vocab: Vocab,
    *,
    meant_for: str | None = None,
    default_applies_to: Sequence[str] = (),
    trigram: Callable[[str], str | None] | None = None,
    title: str | None = None,
) -> AppliesToResult:
    block: str | None
    how: str | None
    if meant_for and meant_for.strip():
        block, how = meant_for.strip(), "index"
    else:
        block, how = locate_block(text)
    if not block:
        from_title = _from_title(title, vocab, trigram)
        return from_title or AppliesToResult()  # §5.3 step 6: no block → 0.10, the LLM decides

    included_block, exclusion_text = _split_exclusions(block)

    result = AppliesToResult(raw=block, source=how)
    phrases = _parts(included_block)
    for phrase in phrases:
        if default_applies_to and phrase in _PRODUCT_NAMES:
            continue
        codes = _map(phrase, vocab, trigram, default_applies_to)
        if codes is None:
            result.unmapped.append(phrase)
            continue
        for code in codes:
            if code not in result.codes:
                result.codes.append(code)
    for phrase in _parts(exclusion_text):
        codes = _map(phrase, vocab, trigram, ())
        for code in codes or []:
            if code not in result.exclusions:
                result.exclusions.append(code)

    total = len([p for p in phrases if not (default_applies_to and p in _PRODUCT_NAMES)])
    mapped = total - len(result.unmapped)
    if total == 0 or mapped == 0:
        result.confidence = 0.40
    elif mapped == total:
        result.confidence = 0.90
    elif mapped / total >= 0.5:
        result.confidence = 0.60
    else:
        result.confidence = 0.40
    return result
