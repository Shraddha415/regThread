"""Light extraction (§5.8) for editorial, community and company-newsroom items.

Input is the title, the feed summary and the first 6,000 characters of the article, **held in memory**. Output
(`LightResult`) is a short own-words summary, cited references, mentioned issuers and companies, topics, a relevance
score, and for community posts a sentiment and a rumour flag. Nothing from the article body is persisted: only
those fields, plus the 300-character feed-summary excerpt, are written.

Two moments use it. At **fetch time** the driver has the body in memory and calls :func:`stash`, which runs the
model (budgeted, logged as ``extract_light``) and keeps its answer in ``extraction_meta['light']`` - the event is
still ``pending`` and the rules stage runs next. At the **llm stage**, :func:`apply_light` merges that stored answer
into the event (no second call), or, if none was stashed (the model was off or the budget exhausted at fetch time),
:func:`run_one` makes the call from the stored excerpt alone (F094).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError
from sqlalchemy.orm import Session

from regthreads.db.models import Event, Vertical
from regthreads.db.repo import extraction as repo
from regthreads.db.repo import llm as llm_repo
from regthreads.extract.llm import merge as merge_module
from regthreads.extract.llm import prompts
from regthreads.extract.llm.budget import Budget
from regthreads.extract.llm.caps import ModelCaps, probe_model
from regthreads.extract.llm.client import LlmError, SchemaInvalid, call_llm
from regthreads.extract.llm.runner import Caller
from regthreads.extract.llm.schemas import LightResult, schema_for
from regthreads.extract.rules import relevance
from regthreads.logging import get_logger
from regthreads.settings import Settings

log = get_logger(__name__)

ARTICLE_CHARS = 6000
MAX_OUTPUT_TOKENS = 400


@dataclass
class LightContext:
    settings: Settings
    caller: Caller
    caps: ModelCaps
    budget: Budget
    system: str
    schema: dict[str, Any]

    @property
    def model(self) -> str:
        return self.caps.model


def make_context(settings: Settings, caller: Caller = call_llm) -> LightContext | None:
    """``None`` when there is no model to ask (the light pass is then simply not run)."""
    model = settings.light_model
    if not model:
        return None
    return LightContext(
        settings=settings,
        caller=caller,
        caps=probe_model(model, settings.llm_price_input_per_mtok, settings.llm_price_output_per_mtok),
        budget=Budget(settings.llm_daily_budget_usd, settings.llm_monthly_budget_usd),
        system=prompts.load("extract_light"),
        schema=schema_for(LightResult, model),
    )


def user_block(title: str, feed_summary: str, text: str) -> str:
    head = f"title: {title}\nfeed summary: {feed_summary}"
    return f"{head}\n\n--- ARTICLE TEXT (first {ARTICLE_CHARS} characters) ---\n{text[:ARTICLE_CHARS]}"


def run_one(
    session: Session, ctx: LightContext, event_id: uuid.UUID, title: str, feed_summary: str, text: str
) -> LightResult | None:
    """Budget-check, call, validate (no repair retry: §5.8 is a cheap pass), and log. ``None`` if the answer was
    invalid. Raises :class:`BudgetError` / :class:`LlmError` for the caller to handle."""
    block = user_block(title, feed_summary, text)
    estimate = ctx.budget.check(session, ctx.caps, len(ctx.system) + len(block), MAX_OUTPUT_TOKENS)
    s = ctx.settings
    try:
        payload, usage = ctx.caller(
            purpose="extract_light", model=ctx.model, system_text=ctx.system, user_block=block, schema=ctx.schema,
            temperature=s.llm_temperature, max_output_tokens=MAX_OUTPUT_TOKENS, timeout_s=s.llm_timeout_s,
            num_retries=s.llm_num_retries, fallbacks=s.fallback_models, enable_prompt_cache=s.llm_enable_prompt_cache,
            structured_output=s.llm_structured_output, price_override_input_per_mtok=s.llm_price_input_per_mtok,
            price_override_output_per_mtok=s.llm_price_output_per_mtok,
        )  # fmt: skip
    except (LlmError, SchemaInvalid) as exc:
        _log(
            session, ctx, event_id, None, "error" if isinstance(exc, LlmError) else "schema_invalid", str(exc), estimate
        )
        raise LlmError(str(exc)) from exc
    try:
        result = LightResult.model_validate(payload)
    except ValidationError as exc:
        _log(session, ctx, event_id, usage, "schema_invalid", str(exc)[:600])
        return None
    _log(session, ctx, event_id, usage, "ok")
    return result


def _log(
    session: Session,
    ctx: LightContext,
    event_id: uuid.UUID,
    usage: Any,
    status: str,
    error: str | None = None,
    estimate: float | None = None,
) -> None:
    llm_repo.record_call(
        session, event_id=event_id, purpose="extract_light", model=usage.model if usage else ctx.model,
        provider=ctx.caps.provider, structured_mode=usage.structured_mode if usage else "prompt",
        input_tokens=usage.input_tokens if usage else 0, output_tokens=usage.output_tokens if usage else 0,
        cache_read_tokens=usage.cache_read_tokens if usage else 0,
        cache_write_tokens=usage.cache_write_tokens if usage else 0,
        cost_usd=usage.cost_usd if usage else estimate,
        cost_source=usage.cost_source if usage else ("estimate" if estimate is not None else "none"),
        latency_ms=usage.latency_ms if usage else None, status=status, error=error,
    )  # fmt: skip


def stash(session: Session, ctx: LightContext, event_id: uuid.UUID, title: str, feed_summary: str, text: str) -> bool:
    """Fetch-time pass: ask the model and keep the answer in ``extraction_meta['light']``. ``True`` if stored."""
    result = run_one(session, ctx, event_id, title, feed_summary, text)
    if result is None:
        return False
    repo.merge_meta(session, event_id, {"light": result.model_dump()})
    return True


def apply_light(session: Session, event: Event, result: LightResult, *, model: str, version: int) -> None:
    """Write a light result onto the event and finish it (``llm_done``). Verticals and relevance follow F058: the
    model decides only inside the rules' undecided band; the summary is its own words; references are filtered
    through the §5.1 grammars."""
    meta = event.extraction_meta or {}
    scores = ((meta.get("verticals") or {}).get("scores")) or {}
    in_band = any(relevance.UNDECIDED_BAND[0] <= float(v) <= relevance.UNDECIDED_BAND[1] for v in scores.values())
    refs, unknown = merge_module.filter_references(result.references_out, set(event.reference_aliases or []))
    values: dict[str, Any] = {
        "summary": result.summary.strip(),
        "references_out": list(dict.fromkeys([*(event.references_out or []), *refs])),
    }
    if in_band or not scores:
        values["verticals"] = [Vertical(v) for v in result.topics] or [Vertical.OTHER]
        values["relevance_score"] = result.relevance_score
    patch = {
        "light": {**result.model_dump(), "unrecognized_refs": unknown},
        "summary": {"source": "llm", "confidence": 0.8, "alt": []},
    }
    repo.write_llm(session, event.id, values, patch, model=model, version=version)
