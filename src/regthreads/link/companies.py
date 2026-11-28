"""Company mention linking (§6.4).

Alias matching (word-boundary, case-insensitive) of ``companies.aliases`` (and the company's name) over title +
summary gives ``event_companies(relation='mentioned')`` at 0.9. A company the model named
(``extraction_meta.llm.mentions_companies`` / ``light.mentions_companies``) that matched no alias exactly is
0.7. An exchange filing or company newsroom post gets ``relation='filer'`` (1.0) from the adapter's
``company_key``. An RBI press release naming a watchlist company *in a penalty or licence context* gets
``relation='affected'`` (0.9).
"""

from __future__ import annotations

import datetime as dt
import re

from sqlalchemy.orm import Session

from regthreads import features
from regthreads.db.models import Company, DocKind, Event, SourceType
from regthreads.db.repo import citations as citations_repo
from regthreads.db.repo import companies as repo
from regthreads.db.repo import pipeline_state
from regthreads.extract.rules.relevance import term_pattern
from regthreads.logging import get_logger
from regthreads.stage import StageReport

log = get_logger(__name__)

WATERMARK_FIELD = "companies"
EXACT, FROM_LLM, FILER, AFFECTED = 0.9, 0.7, 1.0, 0.9
#: §6.4 "RBI press releases naming a watchlist company (penalty, licence)".
PENALTY = re.compile(r"\b(penalt|licen[cs]e|cancel|revok|monetary|impos|cease|directions? (?:under|to))", re.IGNORECASE)


def _names(company: Company) -> list[str]:
    return [n.lower() for n in dict.fromkeys([company.name, *company.aliases]) if n and len(n.strip()) >= 3]


def match_companies(event: Event, companies: list[Company]) -> list[tuple[Company, str, float, str]]:
    """``(company, relation, confidence, evidence)`` for one event."""
    text = f"{event.title}\n{event.summary or ''}".lower()
    meta = event.extraction_meta or {}
    fetched_raw = meta.get("fetch")
    fetched: dict[str, object] = fetched_raw if isinstance(fetched_raw, dict) else {}
    llm_names = {
        str(n).strip().lower()
        for block in (meta.get("llm"), meta.get("light"))
        if isinstance(block, dict)
        for n in block.get("mentions_companies", [])
    }
    out: list[tuple[Company, str, float, str]] = []
    for company in companies:
        names = _names(company)
        exact = next((n for n in names if term_pattern(n).search(text)), None)
        if event.source_type in (SourceType.EXCHANGE, SourceType.COMPANY) and fetched.get("company_key") == company.key:
            out.append((company, "filer", FILER, "listing"))
        if exact:
            out.append((company, "mentioned", EXACT, exact))
            if event.issuer == "RBI" and event.doc_kind == DocKind.PRESS_RELEASE and PENALTY.search(text):
                out.append((company, "affected", AFFECTED, exact))
        elif any(n in llm_names for n in names):
            out.append((company, "mentioned", FROM_LLM, "model"))
    return out


def run(session: Session, *, limit: int = 500) -> StageReport:
    if not features.is_enabled(session, "company_layer"):
        log.info("companies.skipped", reason="feature 'company_layer' is switched off")
        return StageReport("link_companies", skipped=True)
    state = pipeline_state.get(session, pipeline_state.LINK_WATERMARK_KEY) or {}
    raw = state.get(WATERMARK_FIELD)
    watermark = dt.datetime.fromisoformat(raw) if raw else None
    companies = repo.enabled(session)
    batch = citations_repo.changed_since(session, watermark, limit)
    created = 0
    for event in batch:
        for company, relation, confidence, evidence in match_companies(event, companies):
            if repo.link_event_company(session, event.id, company.id, relation, confidence, evidence):
                created += 1
    if batch:
        pipeline_state.set_(
            session,
            pipeline_state.LINK_WATERMARK_KEY,
            {**state, WATERMARK_FIELD: max(e.updated_at for e in batch).isoformat()},
        )
    return StageReport("link_companies", counts={"events": len(batch), "links": created})
