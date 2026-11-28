"""Reference-number grammar and canonicalisation (§5.1).

Every pattern is compiled ``IGNORECASE | VERBOSE`` and has ≥ 5 positive and ≥ 3 negative cases in
`tests/unit/test_refs.py`. Deviations from the §5.1 snippets, each from a finding or a defect found by
those tests (all recorded in `decision.md`):

* **RBI top-level keeps its department** (F048): ``RBI/FED/2015-16/1`` and ``RBI/DPSS/2015-16/1`` are
  different documents; collapsing them onto ``RBI/2015-16/1`` would drop one as a duplicate.
* **SEBI keeps the form it was written in.** §5.1 step 4 says "insert `/P/` if absent", but SEBI uses
  both ``…/P/CIR/2023/131`` and ``…/CIR/P/2018/153``; inserting one into the other invents a reference
  that does not exist. The path is matched lazily so the ``/P`` before ``CIR`` stays in the path.
* **`#` is escaped in `NPCI_REF`**: under `re.VERBOSE` an unescaped ``*99#`` starts a comment.
* **Own vs cited** (F046): *every* match in the header region is the document's own identity — the
  top-level reference becomes `reference_number`, the rest become aliases — and only matches after it are
  citations. Press releases carry their number in the footer, so that region counts as header for them.
* **NPCI citations without a financial year** emit the short form (F047) instead of borrowing the citing
  document's FY, and numbers lose leading zeros (``063`` → ``63``).
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field

from regthreads.extract.rules.dates import DATE, parse_date

_F = re.IGNORECASE | re.VERBOSE

RBI_TOP = re.compile(r"""\bRBI/(?:(?P<dept>[A-Z]{2,5})/)?(?P<fy>\d{4}-\d{2,4})/(?P<seq>\d{1,4})\b""", _F)
RBI_DEPT = re.compile(
    r"""\b(?P<ref>
        (?:A\.?P\.?\s*\(DIR\s*Series\)\s*Circular\.?\s*No\.?\s*\d{1,3})
      | (?:[A-Z]{2,5}(?:\.[A-Z]{1,6}){1,5}\.?(?:\s*No\.?\s*)?[A-Z]{0,3}[\.\-\s]?\d{1,5}(?:/[\dA-Z\.\-]+)*)
      )\s*/\s*(?P<fy>\d{4}-\d{2,4})\b""",
    _F,
)
RBI_PR = re.compile(r"""Press\s+Release\s*:?\s*(?P<fy>\d{4}-\d{2,4})\s*/\s*(?P<seq>\d{1,5})""", _F)

SEBI_NEW = re.compile(
    r"""\bSEBI/HO/(?P<path>[A-Z0-9_\-]+(?:/[A-Z0-9_\-]+)*?)/CIR/(?P<p>P/)?(?P<year>\d{4})/(?P<seq>\d{1,4})\b""", _F
)
SEBI_OLD = re.compile(
    r"""(?<![\w/])CIR/(?P<path>[A-Z]{2,6}(?:/[A-Z]{1,6}){0,3})/(?P<seq>\d{1,4})/(?P<year>\d{4})\b""", _F
)
SEBI_PR = re.compile(r"""\bPR\s*No\.?\s*(?P<seq>\d{1,4})\s*/\s*(?P<year>\d{4})\b""", _F)

NPCI_REF = re.compile(
    r"""\bNPCI/(?:(?P<fy1>\d{4}-\d{2})/)?(?P<product>UPI|RUPAY|IMPS|NACH|AEPS|BBPS|NETC|CTS|NFS|BHIM|\*99\#)
        (?:/[A-Z]{2,8})?/(?:OC[\s\-]?)?(?P<num>\d{1,4})(?P<suffix>[A-Z]?)(?:/(?P<fy2>\d{4}-\d{2}))?\b""",
    _F,
)
NPCI_TITLE = re.compile(r"""\b(?:OC|Operating\s+Circular)\s*[-\u2013]?\s*(?P<num>\d{1,4})(?P<suffix>[A-Z]?)\b""", _F)

#: Kinds, in the order that decides which match becomes `reference_number` (lower wins).
_PRIORITY = {"top_level": 0, "press_release": 0, "departmental": 1, "old": 1, "short": 2, "sebi_pr": 2}
_TRAILING = ".,;:)"


@dataclass(frozen=True)
class Ref:
    canonical: str
    kind: str  # top_level | departmental | press_release | short | old | sebi_pr
    issuer: str  # RBI | SEBI | NPCI
    raw: str
    start: int
    end: int


@dataclass(frozen=True)
class Citation:
    canonical: str
    raw: str
    issuer: str
    cited_date: dt.date | None


@dataclass
class RefResult:
    reference_number: str | None = None
    kind: str | None = None
    #: Every own identifier, primary first: ``(alias, kind)``.
    aliases: list[tuple[str, str]] = field(default_factory=list)
    cited: list[Citation] = field(default_factory=list)


# --------------------------------------------------------------------------- canonicalisation
def norm_fy(raw: str) -> str | None:
    """``2025-2026`` → ``2025-26``; ``None`` for an impossible pair (OCR garbage, §5.1 step 6)."""
    start, _, end = raw.partition("-")
    if not (start.isdigit() and end.isdigit() and len(start) == 4 and len(end) in (2, 4)):
        return None
    if int(end) % 100 != (int(start) + 1) % 100:
        return None
    return f"{start}-{end[-2:]}"


def current_fy_start(today: dt.date) -> int:
    """First calendar year of the Indian financial year containing ``today`` (starts 1 April)."""
    return today.year if today.month >= 4 else today.year - 1


def _fy_ok(fy: str, today: dt.date) -> bool:
    return int(fy[:4]) <= current_fy_start(today) + 1


def _squash(raw: str) -> str:
    """§5.1 step 1: uppercase, dashes unified, whitespace removed, trailing punctuation stripped."""
    return re.sub(r"\s+", "", raw.upper().replace("\u2013", "-").replace("\u2014", "-")).rstrip(_TRAILING)


def _strip_zeros(num: str) -> str:
    return str(int(num))


def _match_to_ref(kind_pattern: str, m: re.Match[str], today: dt.date) -> Ref | None:
    raw = m.group(0)
    s, e = m.start(), m.end()
    if kind_pattern == "rbi_top":
        fy = norm_fy(m["fy"])
        if fy is None or not _fy_ok(fy, today) or int(m["seq"]) > 9999:
            return None
        dept = f"{m['dept'].upper()}/" if m["dept"] else ""
        return Ref(f"RBI/{dept}{fy}/{_strip_zeros(m['seq'])}", "top_level", "RBI", raw, s, e)
    if kind_pattern == "rbi_dept":
        fy = norm_fy(m["fy"])
        if fy is None or not _fy_ok(fy, today):
            return None
        return Ref(f"{_squash(m['ref'])}/{fy}", "departmental", "RBI", raw, s, e)
    if kind_pattern == "rbi_pr":
        fy = norm_fy(m["fy"])
        if fy is None or not _fy_ok(fy, today) or int(m["seq"]) > 9999:
            return None
        return Ref(f"RBI-PR/{fy}/{_strip_zeros(m['seq'])}", "press_release", "RBI", raw, s, e)
    if kind_pattern == "sebi_new":
        year = int(m["year"])
        if year > today.year + 1 or int(m["seq"]) > 9999:
            return None
        path = _squash(m["path"])
        p = "P/" if m["p"] else ""
        return Ref(f"SEBI/HO/{path}/CIR/{p}{year}/{_strip_zeros(m['seq'])}".upper(), "top_level", "SEBI", raw, s, e)
    if kind_pattern == "sebi_old":
        year = int(m["year"])
        if year > today.year + 1 or int(m["seq"]) > 9999:
            return None
        return Ref(f"CIR/{_squash(m['path'])}/{_strip_zeros(m['seq'])}/{year}", "old", "SEBI", raw, s, e)
    if kind_pattern == "sebi_pr":
        year = int(m["year"])
        if year > today.year + 1:
            return None
        return Ref(f"SEBI-PR/{year}/{_strip_zeros(m['seq'])}", "sebi_pr", "SEBI", raw, s, e)
    if kind_pattern == "npci":
        fy = m["fy2"] or m["fy1"]
        if fy is not None and (norm_fy(fy) is None or not _fy_ok(fy, today)):
            return None
        product = m["product"].upper()
        base = f"NPCI/{product}/OC-{_strip_zeros(m['num'])}{m['suffix'].upper()}"
        if fy is None:
            return Ref(base, "short", "NPCI", raw, s, e)
        return Ref(f"{base}/{fy}", "top_level", "NPCI", raw, s, e)
    raise ValueError(kind_pattern)


_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("rbi_top", RBI_TOP),
    ("rbi_pr", RBI_PR),
    ("rbi_dept", RBI_DEPT),
    ("sebi_new", SEBI_NEW),
    ("sebi_old", SEBI_OLD),
    ("sebi_pr", SEBI_PR),
    ("npci", NPCI_REF),
)


def canonical_ref(raw: str, issuer: str, *, today: dt.date | None = None) -> Ref | None:
    """Canonicalise one reference string for ``issuer`` (§5.1), or ``None`` if it is not one."""
    today = today or dt.date.today()
    for name, pattern in _PATTERNS:
        m = pattern.fullmatch(raw.strip().rstrip(_TRAILING))
        if m:
            ref = _match_to_ref(name, m, today)
            if ref and ref.issuer == issuer.upper():
                return ref
    return None


def find_refs(text: str, *, today: dt.date | None = None) -> list[Ref]:
    """Every valid reference in ``text``, in document order, with overlapping matches resolved.

    Where two patterns match overlapping text (``SEBI/HO/…/CIR/2023/131`` also contains a bare
    ``CIR/…``-looking tail; ``RBI/…/2025-26/28`` can sit inside a departmental number) the earlier,
    then longer, match wins.
    """
    today = today or dt.date.today()
    found: list[Ref] = []
    for name, pattern in _PATTERNS:
        for m in pattern.finditer(text):
            ref = _match_to_ref(name, m, today)
            if ref is not None:
                found.append(ref)
    found.sort(key=lambda r: (r.start, -(r.end - r.start)))
    kept: list[Ref] = []
    for ref in found:
        if kept and ref.start < kept[-1].end:
            continue
        kept.append(ref)
    return kept


def npci_ref_from_title(title: str, product: str, published: dt.date) -> Ref | None:
    """§4.3: when a header is missing, build ``NPCI/<PRODUCT>/OC-<n>/<FY>`` from ``OC 95`` + the config's
    product + the FY of the document's *own* date (F047: never for a citation)."""
    m = NPCI_TITLE.search(title)
    if not m:
        return None
    start = current_fy_start(published)
    fy = f"{start}-{str(start + 1)[-2:]}"
    num = f"{_strip_zeros(m['num'])}{m['suffix'].upper()}"
    return Ref(f"NPCI/{product.upper()}/OC-{num}/{fy}", "top_level", "NPCI", m.group(0), m.start(), m.end())


def npci_addendum_target(title: str, product: str) -> Citation | None:
    """§4.3: ``Addendum to OC 95`` cites the base circular, in the short form (the base's own FY is not
    known from the addendum, F047), so it resolves through the base's ``kind='short'`` alias."""
    if not re.search(r"\baddend(?:um|a)\b", title, re.IGNORECASE):
        return None
    m = NPCI_TITLE.search(title)
    if not m:
        return None
    canonical = f"NPCI/{product.upper()}/OC-{_strip_zeros(m['num'])}{m['suffix'].upper()}"
    return Citation(canonical, m.group(0), "NPCI", None)


# --------------------------------------------------------------------------- own vs cited
_TO_LINE = re.compile(r"^\s*To,?\s*$", re.IGNORECASE | re.MULTILINE)
HEADER_CHARS = 600
FOOTER_CHARS = 400
_CITED_DATE = re.compile(rf"^[\s,(]*(?:dated|dt\.?|of)\s+(?P<d>{DATE})", re.IGNORECASE)


def header_region(text: str) -> tuple[int, int]:
    """First 600 characters, or everything above the ``To,`` addressee line if that comes first (F046)."""
    end = min(HEADER_CHARS, len(text))
    m = _TO_LINE.search(text, 0, end)
    if m:
        end = m.start()
    return 0, end


def _cited_date(text: str, end: int) -> dt.date | None:
    m = _CITED_DATE.match(text[end : end + 60])
    return parse_date(m["d"]) if m else None


def _with_npci_fy(own: list[Ref], published: dt.date) -> list[Ref]:
    """§5.1 step 5: an own NPCI reference with no FY gets the one its publication date implies, and the
    short form is kept as an alias so later short citations (F047) still resolve."""
    out: list[Ref] = []
    start = current_fy_start(published)
    fy = f"{start}-{str(start + 1)[-2:]}"
    for ref in own:
        if ref.issuer == "NPCI" and ref.kind == "short":
            out.append(Ref(f"{ref.canonical}/{fy}", "top_level", "NPCI", ref.raw, ref.start, ref.end))
            out.append(ref)
        else:
            out.append(ref)
            if ref.issuer == "NPCI" and ref.kind == "top_level":
                out.append(Ref(ref.canonical.rsplit("/", 1)[0], "short", "NPCI", ref.raw, ref.start, ref.end))
    return out


def analyse(
    text: str,
    *,
    issuer: str,
    doc_kind: str | None = None,
    extra_header: str = "",
    published: dt.date | None = None,
    title: str | None = None,
    product: str | None = None,
    today: dt.date | None = None,
) -> RefResult:
    """Split a document's references into its own identity and its citations (§5.1, F046).

    ``extra_header`` is metadata that stands in for the header region — the RBI index's "Circular Number"
    cell — and is searched as part of it. For NPCI, ``published`` supplies the financial year a bare
    ``OC-95`` lacks (§5.1 step 5, own reference only), and ``title`` + ``product`` rebuild the reference
    when the header has none (§4.3).
    """
    today = today or dt.date.today()
    issuer = issuer.upper()
    body = f"{extra_header}\n{text}" if extra_header else text
    offset = len(extra_header) + 1 if extra_header else 0
    head_start, head_end = 0, offset + header_region(text)[1]
    footer_start = max(0, len(body) - FOOTER_CHARS)

    own: list[Ref] = []
    cited: list[Ref] = []
    is_press_release = doc_kind == "press_release"
    for ref in find_refs(body, today=today):
        if ref.issuer != issuer:
            cited.append(ref)
        elif is_press_release:
            # An RBI press release states its own number in the footer ("Press Release: 2026-2027/1174");
            # a number earlier in the text, or followed by "dated ...", is a reference to another release.
            footer = ref.kind == "press_release" and ref.start >= footer_start
            (own if footer and _cited_date(body, ref.end) is None else cited).append(ref)
        elif ref.start >= head_start and ref.end <= head_end:
            own.append(ref)
        else:
            cited.append(ref)
    if is_press_release and len(own) > 1:
        cited.extend(own[:-1])  # only the last footer number is the release's own
        own = own[-1:]

    if issuer == "NPCI" and published is not None:
        # An addendum's title names the circular it amends ("Addendum to OC 95"); that number is its
        # target, not its own identity (see `npci_addendum_target`).
        if not own and title and product and not re.search(r"\baddend(?:um|a)\b", title, re.IGNORECASE):
            from_title = npci_ref_from_title(title, product, published)
            if from_title:
                own.append(from_title)
        own = _with_npci_fy(own, published)

    result = RefResult()
    if own:
        ordered = sorted(own, key=lambda r: (_PRIORITY.get(r.kind, 9), r.start))
        seen: set[str] = set()
        for ref in ordered:
            if ref.canonical not in seen:
                seen.add(ref.canonical)
                result.aliases.append((ref.canonical, ref.kind))
        result.reference_number, result.kind = result.aliases[0]
    own_set = {a for a, _ in result.aliases}

    seen_cited: set[str] = set()
    for ref in cited:
        if ref.canonical in own_set or ref.canonical in seen_cited:
            continue  # F046: dedupe against the full alias set, so a self-citation never survives
        seen_cited.add(ref.canonical)
        result.cited.append(Citation(ref.canonical, ref.raw, ref.issuer, _cited_date(body, ref.end)))
    return result
