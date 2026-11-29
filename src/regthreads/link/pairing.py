"""Same-issuer announcement pairing (§6.3).

For each press release: candidates are the same issuer's circulars, master directions, notifications and drafts
within ±3 days. A candidate scores 1.0 if its reference number (or an alias) is cited by the press release;
otherwise the Jaccard overlap of the two titles after removing stop words and issuer names. The best candidate
at or above the threshold gets an ``announces`` edge (press release -> document) at 0.85. Ties on score go to
the candidate nearest in time, then the lowest id (deterministic).
"""

from __future__ import annotations

import datetime as dt
import re

from sqlalchemy.orm import Session

from regthreads import features
from regthreads.config_loader import PairingThresholds, load_linking
from regthreads.db.models import Event, LinkOrigin, LinkType
from regthreads.db.repo import citations as citations_repo
from regthreads.db.repo import links as repo
from regthreads.db.repo import pipeline_state
from regthreads.logging import get_logger
from regthreads.stage import StageReport

log = get_logger(__name__)

WATERMARK_FIELD = "pairing"
STOP_WORDS = frozenset(
    (
        "a an and are as at be by for from has have in is it its of on or that the this to under with will "
        "rbi reserve bank india sebi npci securities exchange board national payments corporation press release "
        "directions direction circular master amendment notification"
    ).split()
)


def tokens(title: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", title.lower()) if len(w) > 1 and w not in STOP_WORDS}


def jaccard(a: str, b: str) -> float:
    ta, tb = tokens(a), tokens(b)
    return len(ta & tb) / len(ta | tb) if ta and tb else 0.0


def score(pr: Event, candidate: Event) -> float:
    cited = set(pr.references_out or [])
    own = set(candidate.reference_aliases or [])
    if candidate.reference_number:
        own.add(candidate.reference_number)
    if cited & own:
        return 1.0
    return jaccard(pr.title, candidate.title)


def best_candidate(pr: Event, candidates: list[Event], cfg: PairingThresholds) -> tuple[Event, float] | None:
    scored = [(score(pr, c), c) for c in candidates]
    scored = [(s, c) for s, c in scored if s >= cfg.min_title_jaccard]
    if not scored:
        return None
    best = min(
        scored, key=lambda sc: (-sc[0], abs((sc[1].published_at - pr.published_at).total_seconds()), str(sc[1].id))
    )
    return best[1], best[0]


def run(session: Session, *, cfg: PairingThresholds | None = None, limit: int = 500) -> StageReport:
    if not features.is_enabled(session, "announcement_pairing"):
        log.info("pairing.skipped", reason="feature 'announcement_pairing' is switched off")
        return StageReport("announcement_pairing", skipped=True)
    thresholds = cfg or load_linking().pairing
    state = pipeline_state.get(session, pipeline_state.LINK_WATERMARK_KEY) or {}
    raw = state.get(WATERMARK_FIELD)
    watermark = dt.datetime.fromisoformat(raw) if raw else None
    batch = repo.press_releases_since(session, watermark, limit)
    created = 0
    for pr in batch:
        hit = best_candidate(pr, repo.pairing_candidates(session, pr, thresholds.window_days), thresholds)
        if hit is None:
            continue
        target, value = hit
        if citations_repo.upsert_link(
            session, pr.id, target.id, LinkType.ANNOUNCES, thresholds.announces_confidence, LinkOrigin.RULE,
            {"score": round(value, 3), "via": "reference" if value == 1.0 else "title"},
        ):  # fmt: skip
            created += 1
    if batch:
        pipeline_state.set_(
            session,
            pipeline_state.LINK_WATERMARK_KEY,
            {**state, WATERMARK_FIELD: max(e.updated_at for e in batch).isoformat()},
        )
    return StageReport("announcement_pairing", counts={"press_releases": len(batch), "announces": created})
