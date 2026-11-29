"""The *extract-llm* stage (§2.2, §5.6).

For each eligible event (priority order: regulators by relevance, then exchanges, then the rest): assemble the
input (metadata header + head-and-tail text window), pass `budget.check()`, call the model through
`client.call_llm` (injectable, so tests never leave the machine), validate with Pydantic, repair once on a
schema-invalid answer, merge field by field (`merge.py`) and write ``llm_done``.

Invariants this module is responsible for:

* every call is logged in `llm_calls`, failures included (§13.4-7);
* a `reviewed` row is never selected and the repo refuses to write it (§13.4-3);
* budget exhaustion is not an error: the stage stops, events stay ``rules_done``, and **one** `budget`
  alert is raised per IST day;
* a model with no price stops the stage (a budget cannot be enforced blind);
* a re-run changes nothing: ``llm_done`` rows at the current ``EXTRACTION_VERSION`` are not candidates.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError
from sqlalchemy.orm import Session

from regthreads import features
from regthreads.db.models import (
    AlertKind,
    ChangeType,
    DocKind,
    EffectiveDateKind,
    Event,
    ExtractionStatus,
    RawDocument,
    RetentionPolicy,
    Source,
    SourceType,
    Vertical,
)
from regthreads.db.repo import alerts as alerts_repo
from regthreads.db.repo import entity_types as entity_types_repo
from regthreads.db.repo import extraction as repo
from regthreads.db.repo import llm as llm_repo
from regthreads.extract.llm import merge as merge_module
from regthreads.extract.llm import prompts
from regthreads.extract.llm.budget import Budget, BudgetError, BudgetExhausted, alert_key
from regthreads.extract.llm.caps import ModelCaps, probe_model
from regthreads.extract.llm.client import LlmError, LlmUsage, SchemaInvalid, call_llm
from regthreads.extract.llm.schemas import ExtractionResult, extraction_schema
from regthreads.extract.rules import relevance
from regthreads.ist import to_ist_date
from regthreads.logging import get_logger
from regthreads.settings import Settings, get_settings
from regthreads.stage import StageReport

log = get_logger(__name__)

TAIL_CHARS = 4000
#: Stop after this many consecutive provider errors: the provider is down, retrying every event is noise.
MAX_CONSECUTIVE_ERRORS = 3
#: How many candidates to read per requested event, so skipped (irrelevant) ones do not starve the batch.
OVERSAMPLE = 5

Caller = Callable[..., tuple[dict[str, Any], LlmUsage]]


def text_window(text: str, max_chars: int) -> str:
    """§5.6: ``text[:head] + "\\n[…]\\n" + text[-4000:]`` when longer than the cap (end-of-document clauses)."""
    if len(text) <= max_chars:
        return text
    return text[: max_chars - TAIL_CHARS] + "\n[…]\n" + text[-TAIL_CHARS:]


def rules_state(event: Event) -> merge_module.RulesState:
    """What the rules decided, for the merge to compare the model against. From the snapshot the rules stage took
    (``extraction_meta['rules_values']``); an event from before the snapshot existed falls back to its columns."""
    meta = event.extraction_meta or {}
    own = set(event.reference_aliases or [])
    if event.reference_number:
        own.add(event.reference_number)
    snap = meta.get("rules_values")
    if isinstance(snap, dict):
        stamp = snap.get("effective_date")
        return merge_module.RulesState(
            doc_kind=snap.get("doc_kind"),
            references_out=list(snap.get("references_out") or []),
            effective_date=dt.date.fromisoformat(stamp) if stamp else None,
            effective_date_kind=snap.get("effective_date_kind") or "unknown",
            effective_date_confidence=float(snap.get("effective_date_confidence") or 0.0),
            effective_dates=list(snap.get("effective_dates") or []),
            applies_to=list(snap.get("applies_to") or []),
            applies_to_exclusions=list(snap.get("applies_to_exclusions") or []),
            applies_to_confidence=float(snap.get("applies_to_confidence") or 0.0),
            change_type=snap.get("change_type"),
            change_type_confidence=float(snap.get("change_type_confidence") or 0.0),
            verticals=list(snap.get("verticals") or []),
            relevance_score=float(snap.get("relevance_score") or 0.0),
            scores={k: float(v) for k, v in (snap.get("scores") or {}).items()},
            review_reason=snap.get("review_reason"),
            own_references=own,
        )
    scores = (meta.get("verticals") or {}).get("scores") or {}
    return merge_module.RulesState(
        doc_kind=event.doc_kind.value if event.doc_kind else None,
        references_out=list(event.references_out or []),
        effective_date=event.effective_date,
        effective_date_kind=event.effective_date_kind.value,
        effective_date_confidence=float(event.effective_date_confidence),
        effective_dates=list(event.effective_dates or []),
        applies_to=list(event.applies_to or []),
        applies_to_exclusions=list(event.applies_to_exclusions or []),
        applies_to_confidence=float(event.applies_to_confidence),
        change_type=event.change_type.value if event.change_type else None,
        change_type_confidence=float(event.change_type_confidence),
        verticals=[v.value for v in event.verticals or []],
        relevance_score=float(event.relevance_score),
        scores={k: float(v) for k, v in scores.items()},
        review_reason=event.review_reason,
        own_references=own,
    )


def user_block(event: Event, source: Source, text: str, max_chars: int) -> str:
    """The metadata header (§5.6) followed by the windowed text."""
    meta = event.extraction_meta or {}
    fetched = meta.get("fetch")
    listing: dict[str, Any] = fetched if isinstance(fetched, dict) else {}
    lines = [
        f"source: {source.key}",
        f"issuer: {event.issuer}",
        f"doc_kind (rules): {event.doc_kind.value if event.doc_kind else 'unknown'}",
        f"title: {event.title}",
        f"published_at: {event.published_at.isoformat()}",
        f"applies_to_raw: {event.applies_to_raw or ''}",
        "rules provisional values:",
        f"  effective_date: {event.effective_date} kind={event.effective_date_kind.value} "
        f"conf={event.effective_date_confidence:.2f}",
        f"  applies_to: {','.join(event.applies_to or [])} conf={event.applies_to_confidence:.2f}",
        f"  change_type: {event.change_type.value if event.change_type else 'unknown'} "
        f"conf={event.change_type_confidence:.2f}",
        f"  references_out: {', '.join(event.references_out or [])}",
        f"  verticals: {','.join(v.value for v in event.verticals or [])} relevance={event.relevance_score:.2f}",
    ]
    if listing.get("department"):
        lines.append(f"index department: {listing['department']}")
    if listing.get("meant_for"):
        lines.append(f"index meant_for: {listing['meant_for']}")
    return "\n".join(lines) + "\n\n--- DOCUMENT TEXT ---\n" + text_window(text, max_chars)


@dataclass(frozen=True)
class PlannedCall:
    event: Event
    system: str
    user: str
    estimate_usd: float | None


def _document_text(event: Event, raw: RawDocument | None) -> str:
    """Full text for full-retention sources; the stored excerpt otherwise (F094: bodies are not kept)."""
    return (raw.text if raw is not None and raw.text else event.excerpt) or ""


def _coerce(values: dict[str, Any]) -> dict[str, Any]:
    out = dict(values)
    if "effective_date_kind" in out:
        out["effective_date_kind"] = EffectiveDateKind(out["effective_date_kind"])
    if "change_type" in out:
        out["change_type"] = ChangeType(out["change_type"])
    if "verticals" in out:
        out["verticals"] = [Vertical(v) for v in out["verticals"]]
    if "doc_kind" in out:
        out["doc_kind"] = DocKind(out["doc_kind"])
    return out


def plan(session: Session, settings: Settings, limit: int) -> list[PlannedCall]:
    """What a real run would send, without sending it (``extract llm --dry-run``)."""
    model = settings.require_llm_model()
    caps = probe_model(model, settings.llm_price_input_per_mtok, settings.llm_price_output_per_mtok)
    system = prompts.extract_system([(e.code, e.label) for e in entity_types_repo.list_all(session)])
    gate = features.is_enabled(session, "relevance_gate")
    planned: list[PlannedCall] = []
    for event, raw, source in repo.llm_candidates(session, settings.extraction_version, limit * OVERSAMPLE):
        if len(planned) >= limit:
            break
        if is_light(source):
            continue  # light items use the cheap pass of §5.8, shown by `extract llm` as it runs
        if event.extraction_status == ExtractionStatus.RULES_DONE and not _eligible(event, source, gate):
            continue
        user = user_block(event, source, _document_text(event, raw), settings.llm_max_input_chars)
        estimate = caps.estimate_usd((len(system) + len(user)) // 4, settings.llm_max_output_tokens)
        planned.append(PlannedCall(event, system, user, estimate))
    return planned


def _eligible(event: Event, source: Source, gate: bool) -> bool:
    undecided = bool(((event.extraction_meta or {}).get("verticals") or {}).get("undecided"))
    return relevance.needs_llm(
        relevance_score=float(event.relevance_score),
        undecided=undecided,
        is_regulator=source.source_type == SourceType.REGULATOR,
        applies_to_confidence=float(event.applies_to_confidence),
        gate_enabled=gate,
    )


def _log_call(
    session: Session,
    event_id: uuid.UUID | None,
    caps: ModelCaps,
    usage: LlmUsage | None,
    status: str,
    error: str | None = None,
    estimate: float | None = None,
) -> None:
    """Log a call. With no usage (the provider failed or the answer was not JSON) the call may still have been billed,
    so the pre-call estimate is charged under the cost source ``estimate`` (D-165) instead of $0."""
    llm_repo.record_call(
        session,
        event_id=event_id,
        purpose="extract",
        model=usage.model if usage else caps.model,
        provider=caps.provider,
        structured_mode=usage.structured_mode if usage else "prompt",
        input_tokens=usage.input_tokens if usage else 0,
        output_tokens=usage.output_tokens if usage else 0,
        cache_read_tokens=usage.cache_read_tokens if usage else 0,
        cache_write_tokens=usage.cache_write_tokens if usage else 0,
        cost_usd=usage.cost_usd if usage else estimate,
        cost_source=usage.cost_source if usage else ("estimate" if estimate is not None else "none"),
        latency_ms=usage.latency_ms if usage else None,
        status=status,
        error=error,
    )


def extract_one(
    session: Session,
    event: Event,
    *,
    system: str,
    user: str,
    caps: ModelCaps,
    budget: Budget,
    settings: Settings,
    caller: Caller,
) -> ExtractionResult | None:
    """Budget-check, call, validate; one repair retry. Returns ``None`` when the answer stayed invalid.

    Raises :class:`BudgetError` (stop the stage) or :class:`LlmError` (provider failure).
    """
    schema = extraction_schema(caps.model)
    block = user
    error = ""
    for _attempt in (1, 2):
        estimate = budget.check(session, caps, len(system) + len(block), settings.llm_max_output_tokens)
        try:
            payload, usage = caller(
                purpose="extract",
                model=caps.model,
                system_text=system,
                user_block=block,
                schema=schema,
                temperature=settings.llm_temperature,
                max_output_tokens=settings.llm_max_output_tokens,
                timeout_s=settings.llm_timeout_s,
                num_retries=settings.llm_num_retries,
                fallbacks=settings.fallback_models,
                enable_prompt_cache=settings.llm_enable_prompt_cache,
                structured_output=settings.llm_structured_output,
                price_override_input_per_mtok=settings.llm_price_input_per_mtok,
                price_override_output_per_mtok=settings.llm_price_output_per_mtok,
            )
        except SchemaInvalid as exc:  # non-JSON answer: the client has no usage to report
            _log_call(session, event.id, caps, None, "schema_invalid", str(exc), estimate)
            error = str(exc)
        except LlmError as exc:
            _log_call(session, event.id, caps, None, "error", str(exc), estimate)
            raise
        else:
            try:
                result = ExtractionResult.model_validate(payload)
            except ValidationError as exc:
                error = str(exc)[:600]
                _log_call(session, event.id, caps, usage, "schema_invalid", error)
            else:
                _log_call(session, event.id, caps, usage, "ok")
                if usage.cost_source == "none":
                    raise BudgetError(f"no pricing for model {usage.model!r}: the call cost is unknown")
                return result
        block = user + f"\n\nPrevious output failed validation: {error}"
    return None


def run(
    session: Session,
    *,
    settings: Settings | None = None,
    limit: int = 50,
    caller: Caller = call_llm,
    oldest_first: bool = False,
) -> StageReport:
    settings = settings or get_settings()
    if not features.is_enabled(session, "llm_extraction"):
        log.info("llm.skipped", reason="feature 'llm_extraction' is switched off")
        return StageReport("extract_llm", skipped=True)
    if not settings.llm_model:
        log.info("llm.skipped", reason="LLM_MODEL is not set")
        return StageReport("extract_llm", skipped=True, note="LLM_MODEL is not set")

    model = settings.llm_model
    caps = probe_model(model, settings.llm_price_input_per_mtok, settings.llm_price_output_per_mtok)
    budget = Budget(settings.llm_daily_budget_usd, settings.llm_monthly_budget_usd)
    report = StageReport("extract_llm", counts={"extracted": 0, "skipped": 0, "invalid": 0, "errors": 0})
    counts = report.counts
    vocabulary = entity_types_repo.list_all(session)
    system = prompts.extract_system([(e.code, e.label) for e in vocabulary])
    codes = {e.code for e in vocabulary}
    gate = features.is_enabled(session, "relevance_gate")
    consecutive_errors = 0

    candidates = repo.llm_candidates(
        session, settings.extraction_version, limit * OVERSAMPLE, oldest_first=oldest_first
    )
    for event, raw, source in candidates:
        if counts["extracted"] + counts["invalid"] + counts["errors"] >= limit:
            break
        event_id = event.id
        if is_light(source):
            outcome = _light_candidate(session, event, source, settings, caller, report)
            consecutive_errors = consecutive_errors + 1 if outcome == "error" else 0
            if outcome == "budget" or consecutive_errors >= MAX_CONSECUTIVE_ERRORS:
                report.note = report.note or "provider errors; stopped"
                break
            continue
        if event.extraction_status == ExtractionStatus.RULES_DONE and not _eligible(event, source, gate):
            repo.mark_skipped(session, event_id, "irrelevant")
            counts["skipped"] += 1
            continue
        user = user_block(event, source, _document_text(event, raw), settings.llm_max_input_chars)
        try:
            result = extract_one(
                session, event, system=system, user=user, caps=caps, budget=budget, settings=settings, caller=caller
            )
        except BudgetError as exc:
            created = alerts_repo.raise_once(session, AlertKind.BUDGET, str(exc), key=alert_key(exc))
            log.warning("llm.budget_stop", reason=str(exc), alert_created=created)
            report.note = "budget exhausted" if isinstance(exc, BudgetExhausted) else str(exc)
            break
        except LlmError as exc:
            counts["errors"] += 1
            consecutive_errors += 1
            log.warning("llm.provider_error", event_id=str(event_id), error=str(exc)[:200])
            if consecutive_errors >= MAX_CONSECUTIVE_ERRORS:
                report.note = "provider errors; stopped"
                break
            continue
        consecutive_errors = 0
        if result is None:
            repo.record_llm_failure(session, event_id, "schema invalid after one repair retry")
            counts["invalid"] += 1
            continue
        merged = merge_module.merge(
            rules_state(event),
            result,
            published=to_ist_date(event.published_at),
            vocabulary=codes,
            model=model,
            version=settings.extraction_version,
        )
        repo.write_llm(
            session, event_id, _coerce(merged.values), merged.meta, model=model, version=settings.extraction_version
        )
        from regthreads.link import threads as threads_stage

        threads_stage.recompute_for_event(session, event)  # a new date or kind must reach the thread
        counts["extracted"] += 1
    return report


def is_light(source: Source) -> bool:
    """§5.8: editorial and community items, and a company newsroom's posts, get the light pass - anything whose
    retention is not `full` (its body is not stored)."""
    return (
        source.source_type in (SourceType.EDITORIAL, SourceType.COMMUNITY) or source.retention != RetentionPolicy.FULL
    )


def _light_candidate(
    session: Session, event: Event, source: Source, settings: Settings, caller: Caller, report: StageReport
) -> str:
    """One non-fact item: apply the answer stashed at fetch time (no call), or ask from the stored excerpt."""
    from regthreads.extract.llm import light

    layer = {SourceType.EDITORIAL: "news_layer", SourceType.COMMUNITY: "community_layer"}.get(
        source.source_type, "company_layer"
    )
    if not features.is_enabled(session, layer):
        return "skipped"
    counts = report.counts
    stored = (event.extraction_meta or {}).get("light")
    result = None
    if stored:
        result = light.LightResult.model_validate(stored)
    else:
        ctx = light.make_context(settings, caller)
        if ctx is None:
            return "skipped"
        try:
            result = light.run_one(
                session,
                ctx,
                event.id,
                event.title,
                str((event.extraction_meta or {}).get("fetch", {}).get("feed_summary", "")),
                event.excerpt or event.title,
            )
        except BudgetError as exc:
            alerts_repo.raise_once(session, AlertKind.BUDGET, str(exc), key=alert_key(exc))
            report.note = "budget exhausted" if isinstance(exc, BudgetExhausted) else str(exc)
            return "budget"
        except LlmError as exc:
            counts["errors"] += 1
            log.warning("llm.light_error", event_id=str(event.id), error=str(exc)[:200])
            return "error"
        if result is None:
            counts["invalid"] += 1
            return "invalid"
    light.apply_light(
        session, event, result, model=settings.light_model or settings.llm_model, version=settings.extraction_version
    )
    counts["extracted"] += 1
    return "done"


def estimated_usd(planned: list[PlannedCall]) -> float | None:
    parts = [p.estimate_usd for p in planned]
    return None if any(p is None for p in parts) else float(sum(p for p in parts if p is not None))


__all__ = ["PlannedCall", "dt", "plan", "run", "text_window", "user_block"]
