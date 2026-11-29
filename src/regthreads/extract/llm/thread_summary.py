"""Thread summaries (§5.7): the light model writes <= 120 words about a thread, when it is stale.

Rules: only threads with ``summary_stale``; at most one successful regeneration per thread per IST day; threads
with two or more issuers first; every call goes through the Phase 2 budget and is logged in `llm_calls`
(purpose ``thread_summary``). The thread's title stays the root's title (§6.6); only ``summary`` is written.
"""

from __future__ import annotations

import datetime as dt

from pydantic import ValidationError
from sqlalchemy.orm import Session

from regthreads import features
from regthreads.db.models import AlertKind, Thread
from regthreads.db.repo import alerts as alerts_repo
from regthreads.db.repo import llm as llm_repo
from regthreads.db.repo import threads as repo
from regthreads.extract.llm import prompts
from regthreads.extract.llm.budget import Budget, BudgetError, BudgetExhausted, alert_key
from regthreads.extract.llm.caps import probe_model
from regthreads.extract.llm.client import LlmError, SchemaInvalid, call_llm
from regthreads.extract.llm.runner import Caller
from regthreads.extract.llm.schemas import ThreadSummaryResult, schema_for
from regthreads.ist import ist_midnight, to_ist_date
from regthreads.logging import get_logger
from regthreads.settings import Settings, get_settings
from regthreads.stage import StageReport

log = get_logger(__name__)


def members_block(session: Session, thread: Thread) -> str:
    lines = []
    for member, event in repo.member_rows(session, thread.id):
        when = to_ist_date(event.published_at).isoformat()
        kind = event.doc_kind.value if event.doc_kind else "unknown"
        lines.append(
            f"- [{member.role.value}] {when} {event.issuer} {kind}: {event.title}"
            + (f" - {event.summary}" if event.summary else "")
        )
    current = (
        f"current effective date: {thread.current_effective_date}"
        if thread.current_effective_date
        else "no current effective date"
    )
    return f"thread title: {thread.title}\n{current}\nmembers, oldest first:\n" + "\n".join(lines)


def run(
    session: Session,
    *,
    settings: Settings | None = None,
    caller: Caller = call_llm,
    limit: int = 10,
    now: dt.datetime | None = None,
) -> StageReport:
    settings = settings or get_settings()
    if not features.is_enabled(session, "thread_summaries"):
        log.info("thread_summary.skipped", reason="feature 'thread_summaries' is switched off")
        return StageReport("thread_summary", skipped=True)
    model = settings.light_model
    if not model:
        return StageReport("thread_summary", skipped=True, note="no LLM model is configured")
    caps = probe_model(model, settings.llm_price_input_per_mtok, settings.llm_price_output_per_mtok)
    budget = Budget(settings.llm_daily_budget_usd, settings.llm_monthly_budget_usd)
    system = prompts.load("thread_summary")
    schema = schema_for(ThreadSummaryResult, model)
    day_start = ist_midnight(to_ist_date(now or dt.datetime.now(dt.UTC))).astimezone(dt.UTC)
    report = StageReport("thread_summary", counts={"summarised": 0, "invalid": 0, "errors": 0})

    for thread in repo.stale_for_summary(session, day_start, limit):
        thread_id = thread.id
        user = members_block(session, thread)
        try:
            budget.check(session, caps, len(system) + len(user), 600, now=now)
            payload, usage = caller(
                purpose="thread_summary", model=model, system_text=system, user_block=user, schema=schema,
                temperature=settings.llm_temperature, max_output_tokens=600, timeout_s=settings.llm_timeout_s,
                num_retries=settings.llm_num_retries, fallbacks=settings.fallback_models,
                enable_prompt_cache=settings.llm_enable_prompt_cache, structured_output=settings.llm_structured_output,
                price_override_input_per_mtok=settings.llm_price_input_per_mtok,
                price_override_output_per_mtok=settings.llm_price_output_per_mtok,
            )  # fmt: skip
        except BudgetError as exc:
            alerts_repo.raise_once(session, AlertKind.BUDGET, str(exc), key=alert_key(exc), now=now)
            report.note = "budget exhausted" if isinstance(exc, BudgetExhausted) else str(exc)
            break
        except (LlmError, SchemaInvalid) as exc:
            llm_repo.record_call(session, event_id=None, thread_id=thread_id, purpose="thread_summary", model=model,
                                 provider=caps.provider, structured_mode="prompt", cost_usd=None, cost_source="none",
                                 latency_ms=None, status="error" if isinstance(exc, LlmError) else "schema_invalid",
                                 error=str(exc))  # fmt: skip
            report.counts["errors"] += 1
            continue
        try:
            result = ThreadSummaryResult.model_validate(payload)
            status, error = "ok", None
        except ValidationError as exc:
            result, status, error = None, "schema_invalid", str(exc)[:600]
        llm_repo.record_call(session, event_id=None, thread_id=thread_id, purpose="thread_summary", model=usage.model,
                             provider=caps.provider, structured_mode=usage.structured_mode,
                             input_tokens=usage.input_tokens,
                             output_tokens=usage.output_tokens, cost_usd=usage.cost_usd, cost_source=usage.cost_source,
                             latency_ms=usage.latency_ms, status=status, error=error)  # fmt: skip
        if result is None:
            report.counts["invalid"] += 1
            continue
        repo.write_summary(session, thread_id, result.summary.strip())
        report.counts["summarised"] += 1
    return report
