"""The extract-llm stage (§5.6) with a mocked model: ordering, merge, repair, budget, logging, idempotency."""

from __future__ import annotations

import datetime as dt

import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from regthreads import features
from regthreads.cli import app
from regthreads.db.models import Alert, AlertKind, Event, ExtractionStatus, LlmCall, SourceType, Vertical
from regthreads.db.repo import alerts as alerts_repo
from regthreads.db.repo import sources as sources_repo
from regthreads.extract.llm import runner
from regthreads.extract.llm.budget import Budget, BudgetExhausted, NoPricing
from regthreads.extract.llm.caps import probe_model
from tests.integration.factories import make_event, make_source
from tests.llm_helpers import INVALID_PAYLOAD, FakeLlm, NotJson, ProviderDown, payload, settings

pytestmark = pytest.mark.integration

TEXT = "RBI/2026-2027/300\nSeptember 22, 2026\nAll Payment Aggregators\nMadam/Sir\nMerchant onboarding. " * 5


def events(s: Session, n: int = 1, *, relevance: float = 0.6, source_key: str = "rbi_notifications", **kw: object) -> list[Event]:
    source = sources_repo.get_by_key(s, source_key)
    assert source is not None
    return [
        make_event(
            s, source, title=f"Doc {i}", text=TEXT + str(i), status=ExtractionStatus.RULES_DONE,
            relevance_score=relevance, verticals=[Vertical.PAYMENTS], **kw,  # type: ignore[arg-type]
        )
        for i in range(n)
    ]  # fmt: skip


@pytest.fixture
def db(synced_db: Engine) -> Engine:
    return synced_db


def llm_calls(s: Session) -> list[LlmCall]:
    return list(s.execute(select(LlmCall).order_by(LlmCall.id)).scalars())


# --------------------------------------------------------------------------- the happy path
def test_an_event_is_extracted_merged_and_logged(db: Engine) -> None:
    with Session(bind=db) as s:
        (event,) = events(s)
        fake = FakeLlm()
        report = runner.run(s, settings=settings(), caller=fake)
        assert report.counts == {"extracted": 1, "skipped": 0, "invalid": 0, "errors": 0}
        s.refresh(event)
        assert event.extraction_status == ExtractionStatus.LLM_DONE
        assert event.extraction_model == "test/model" and event.extraction_version == 1
        assert event.summary and event.summary.startswith("Payment aggregators must")
        assert event.effective_date == dt.date(2027, 4, 1) and event.applies_to == ["PA", "PPI_ISSUER"]
        assert "RBI/2025-26/148" in event.references_out
        assert event.extraction_meta["effective_date"]["source"] == "llm"
        assert event.extraction_meta["llm"]["mentions_companies"] == ["Acme Pay"]
        # identity is never the model's
        assert event.reference_number is None and event.reference_aliases == []

        (call,) = llm_calls(s)
        assert (call.event_id, call.purpose, call.status, call.model, call.cost_source) == (event.id, "extract", "ok", "test/model", "override")
        assert float(call.cost_usd) == pytest.approx(0.001) and call.input_tokens == 900

        sent = fake.calls[0]
        assert sent["purpose"] == "extract" and sent["model"] == "test/model"
        assert "PA — Payment Aggregators" in sent["system_text"]  # the vocabulary came from the database
        assert "source: rbi_notifications" in sent["user_block"] and "--- DOCUMENT TEXT ---" in sent["user_block"]
        assert sent["schema"]["additionalProperties"] is False


def test_a_second_run_makes_no_new_calls_and_changes_nothing(db: Engine) -> None:
    with Session(bind=db) as s:
        events(s, 3)
        fake = FakeLlm()
        runner.run(s, settings=settings(), caller=fake)
        before = s.execute(select(Event.id, Event.updated_at, Event.extraction_status)).all()
        calls = len(llm_calls(s))
        again = runner.run(s, settings=settings(), caller=fake)
        assert again.counts == {"extracted": 0, "skipped": 0, "invalid": 0, "errors": 0}
        assert len(llm_calls(s)) == calls == 3 and len(fake.calls) == 3
        assert s.execute(select(Event.id, Event.updated_at, Event.extraction_status)).all() == before


def test_bumping_the_extraction_version_reprocesses_oldest_first(db: Engine) -> None:
    with Session(bind=db) as s:
        events(s, 2)
        runner.run(s, settings=settings(), caller=FakeLlm())
        fake = FakeLlm()
        assert runner.run(s, settings=settings(extraction_version=1), caller=fake).counts["extracted"] == 0
        assert runner.run(s, settings=settings(extraction_version=2), caller=fake).counts["extracted"] == 2
        assert {e.extraction_version for e in s.execute(select(Event)).scalars()} == {2}


def test_a_reviewed_event_is_never_selected_or_written(db: Engine) -> None:
    with Session(bind=db) as s:
        source = sources_repo.get_by_key(s, "rbi_notifications")
        reviewed = make_event(s, source, text=TEXT, status=ExtractionStatus.REVIEWED, summary="Hand-written.", relevance_score=0.9)  # type: ignore[arg-type]
        fake = FakeLlm()
        assert runner.run(s, settings=settings(), caller=fake).counts["extracted"] == 0 and fake.calls == []
        from regthreads.db.repo import extraction as repo

        repo.write_llm(s, reviewed.id, {"summary": "overwritten"}, {}, model="m", version=9)  # the repo refuses it too
        s.refresh(reviewed)
        assert reviewed.summary == "Hand-written." and reviewed.extraction_version == 0


# --------------------------------------------------------------------------- eligibility and ordering
def test_irrelevant_events_are_skipped_without_a_call_and_leave_the_queue(db: Engine) -> None:
    with Session(bind=db) as s:
        (low,) = events(s, relevance=0.0, applies_to_confidence=0.9)
        (high,) = events(s, relevance=0.8)
        fake = FakeLlm()
        report = runner.run(s, settings=settings(), caller=fake)
        assert (report.counts["skipped"], report.counts["extracted"], len(fake.calls)) == (1, 1, 1)
        s.refresh(low)
        assert low.extraction_status == ExtractionStatus.SKIPPED and low.review_reason == "irrelevant"
        assert runner.run(s, settings=settings(), caller=fake).counts["skipped"] == 0
        assert high.id


def test_an_unaddressed_regulator_document_is_always_worth_a_call(db: Engine) -> None:
    with Session(bind=db) as s:
        (event,) = events(s, relevance=0.0, applies_to_confidence=0.1)
        assert runner.run(s, settings=settings(), caller=FakeLlm()).counts["extracted"] == 1
        s.refresh(event)
        assert event.extraction_status == ExtractionStatus.LLM_DONE


def test_with_the_relevance_gate_off_everything_is_sent(db: Engine) -> None:
    with Session(bind=db) as s:
        (event,) = events(s, relevance=0.0, applies_to_confidence=0.9)
        features.set_enabled(s, "relevance_gate", False)
        assert runner.run(s, settings=settings(), caller=FakeLlm()).counts["extracted"] == 1
        s.refresh(event)
        assert event.extraction_status == ExtractionStatus.LLM_DONE


def test_regulators_go_first_by_relevance_then_exchanges_then_the_rest(db: Engine) -> None:
    with Session(bind=db) as s:
        rbi = sources_repo.get_by_key(s, "rbi_notifications")
        company = make_source(s, "newsroom_demo", issuer="Demo", source_type=SourceType.COMPANY, is_fact_source=False)
        bse = make_source(s, "bse_demo", issuer="BSE", source_type=SourceType.EXCHANGE)
        mk = lambda src, title, rel: make_event(s, src, title=title, text=TEXT + title, status=ExtractionStatus.RULES_DONE, relevance_score=rel)  # noqa: E731
        mk(company, "company", 0.95)
        mk(bse, "exchange", 0.9)
        mk(rbi, "regulator-low", 0.5)
        mk(rbi, "regulator-high", 0.7)
        fake = FakeLlm()
        runner.run(s, settings=settings(), caller=fake)
        order = [c["user_block"].split("title: ")[1].splitlines()[0] for c in fake.calls]
        assert order == ["regulator-high", "regulator-low", "exchange", "company"]


def test_the_limit_caps_the_batch(db: Engine) -> None:
    with Session(bind=db) as s:
        events(s, 4)
        fake = FakeLlm()
        assert runner.run(s, settings=settings(), caller=fake, limit=2).counts["extracted"] == 2 and len(fake.calls) == 2


# --------------------------------------------------------------------------- validation, repair, failures
def test_a_schema_invalid_answer_gets_one_repair_retry_then_succeeds(db: Engine) -> None:
    with Session(bind=db) as s:
        (event,) = events(s)
        fake = FakeLlm(INVALID_PAYLOAD, payload())
        assert runner.run(s, settings=settings(), caller=fake).counts["extracted"] == 1
        assert "Previous output failed validation:" in fake.calls[1]["user_block"]
        assert "Previous output failed validation:" not in fake.calls[0]["user_block"]
        assert [c.status for c in llm_calls(s)] == ["schema_invalid", "ok"]  # the failure is logged too
        s.refresh(event)
        assert event.extraction_status == ExtractionStatus.LLM_DONE


def test_still_invalid_after_the_retry_flags_the_event_and_it_stays_rules_done(db: Engine) -> None:
    with Session(bind=db) as s:
        (event,) = events(s)
        fake = FakeLlm(INVALID_PAYLOAD)
        report = runner.run(s, settings=settings(), caller=fake)
        assert report.counts["invalid"] == 1 and len(fake.calls) == 2
        s.refresh(event)
        assert event.extraction_status == ExtractionStatus.RULES_DONE
        assert (event.needs_review, event.review_reason) == (True, "llm_schema_invalid")
        assert event.extraction_meta["llm_failures"] == 1
        assert [c.status for c in llm_calls(s)] == ["schema_invalid", "schema_invalid"]


def test_an_event_that_keeps_failing_is_left_alone_after_two_runs(db: Engine) -> None:
    with Session(bind=db) as s:
        events(s)
        fake = FakeLlm(INVALID_PAYLOAD)
        runner.run(s, settings=settings(), caller=fake)
        runner.run(s, settings=settings(), caller=fake)
        calls = len(fake.calls)
        runner.run(s, settings=settings(), caller=fake)
        assert len(fake.calls) == calls == 4  # no third attempt: it is waiting for a person


def test_non_json_output_is_a_schema_failure_and_is_logged(db: Engine) -> None:
    with Session(bind=db) as s:
        events(s)
        runner.run(s, settings=settings(), caller=FakeLlm(NotJson(), payload()))
        statuses = [(c.status, c.input_tokens) for c in llm_calls(s)]
        assert statuses == [("schema_invalid", 0), ("ok", 900)]


def test_provider_errors_are_logged_and_three_in_a_row_stop_the_stage(db: Engine) -> None:
    with Session(bind=db) as s:
        events(s, 5)
        fake = FakeLlm(ProviderDown())
        report = runner.run(s, settings=settings(), caller=fake)
        assert report.counts["errors"] == 3 and report.note == "provider errors; stopped" and len(fake.calls) == 3
        assert [c.status for c in llm_calls(s)] == ["error"] * 3
        assert all(e.extraction_status == ExtractionStatus.RULES_DONE for e in s.execute(select(Event)).scalars())


def test_one_provider_error_does_not_stop_the_rest(db: Engine) -> None:
    with Session(bind=db) as s:
        events(s, 2)
        report = runner.run(s, settings=settings(), caller=FakeLlm(ProviderDown(), payload()))
        assert (report.counts["errors"], report.counts["extracted"]) == (1, 1)


# --------------------------------------------------------------------------- budget
def test_with_a_zero_cap_the_stage_exits_cleanly_and_writes_exactly_one_budget_alert(db: Engine) -> None:
    with Session(bind=db) as s:
        evs = events(s, 3)
        fake = FakeLlm()
        capped = settings(llm_daily_budget_usd=0.0)
        report = runner.run(s, settings=capped, caller=fake)
        assert fake.calls == [] and report.note == "budget exhausted" and report.counts["extracted"] == 0
        assert all(s.get(Event, e.id).extraction_status == ExtractionStatus.RULES_DONE for e in evs)  # type: ignore[union-attr]
        runner.run(s, settings=capped, caller=fake)  # the next tick the same day
        runner.run(s, settings=capped, caller=fake)
        alerts = list(s.execute(select(Alert)).scalars())
        assert len(alerts) == 1 and alerts[0].kind == AlertKind.BUDGET and "daily" in alerts[0].message
        assert alerts[0].fingerprint.startswith("budget:exhausted:")
        assert s.execute(select(func.count()).select_from(LlmCall)).scalar_one() == 0


def test_a_new_day_gets_a_new_alert(db: Engine) -> None:
    with Session(bind=db) as s:
        now = dt.datetime(2026, 11, 29, 3, 0, tzinfo=dt.UTC)
        assert alerts_repo.raise_once(s, AlertKind.BUDGET, "m", now=now) is True
        assert alerts_repo.raise_once(s, AlertKind.BUDGET, "m", now=now + dt.timedelta(hours=5)) is False
        assert alerts_repo.raise_once(s, AlertKind.BUDGET, "m", now=now + dt.timedelta(days=1)) is True
        assert alerts_repo.raise_once(s, AlertKind.BUDGET, "other source", source_id=None, now=now) is False


def test_the_alert_day_is_the_ist_day(db: Engine) -> None:
    """23:45 IST and 00:30 IST are 18:15 and 19:00 UTC the same UTC day, but two IST days."""
    with Session(bind=db) as s:
        late = dt.datetime(2026, 10, 15, 18, 15, tzinfo=dt.UTC)
        assert alerts_repo.raise_once(s, AlertKind.BUDGET, "m", now=late) is True
        assert alerts_repo.raise_once(s, AlertKind.BUDGET, "m", now=late + dt.timedelta(minutes=45)) is True


def test_the_cap_is_spent_across_calls_and_stops_the_stage_part_way(db: Engine) -> None:
    with Session(bind=db) as s:
        events(s, 4)
        # each call is recorded at $0.001; with cap = estimate + $0.0015 two calls fit and a third does not
        estimate = runner.plan(s, settings(), limit=1)[0].estimate_usd
        assert estimate
        fake = FakeLlm()
        report = runner.run(s, settings=settings(llm_daily_budget_usd=estimate + 0.0015), caller=fake)
        assert report.counts["extracted"] == 2 and report.note == "budget exhausted"
        assert s.execute(select(func.count()).select_from(Alert)).scalar_one() == 1


def test_the_monthly_cap_applies_too(db: Engine) -> None:
    with Session(bind=db) as s:
        events(s, 1)
        report = runner.run(s, settings=settings(llm_monthly_budget_usd=0.0), caller=FakeLlm())
        assert report.note == "budget exhausted"
        assert "monthly" in s.execute(select(Alert.message)).scalar_one()


def test_budget_windows_are_ist_and_prices_come_through_caps(db: Engine) -> None:
    with Session(bind=db) as s:
        caps = probe_model("test/model", 1.0, 2.0)
        budget = Budget(1.0, 10.0)
        assert budget.estimate(caps, 4000, 1200) == pytest.approx((1000 * 1.0 + 1200 * 2.0) / 1e6)
        # spend recorded 23:50 IST yesterday does not count against today's IST window
        from regthreads.db.repo import llm as llm_repo

        llm_repo.record_call(s, event_id=None, purpose="extract", model="test/model", provider="test", structured_mode="prompt",
                             cost_usd=0.99, cost_source="override", latency_ms=1, status="ok")  # fmt: skip
        s.execute(LlmCall.__table__.update().values(created_at=dt.datetime(2026, 11, 28, 18, 20, tzinfo=dt.UTC)))  # 23:50 IST on the 28th
        now = dt.datetime(2026, 11, 29, 3, 0, tzinfo=dt.UTC)  # 08:30 IST on the 29th
        assert Budget(0.5, 10.0).check(s, caps, 4000, 1200, now=now) > 0  # yesterday's $0.99 is outside today's window
        # ...but five minutes after it, on the same IST day (23:55 IST on the 28th), it does
        with pytest.raises(BudgetExhausted, match="daily"):
            Budget(0.5, 10.0).check(s, caps, 4000, 1200, now=dt.datetime(2026, 11, 28, 18, 25, tzinfo=dt.UTC))
        # the month window does include it
        with pytest.raises(BudgetExhausted, match="monthly"):
            Budget(100.0, 0.5).check(s, caps, 4000, 1200, now=now)


def test_a_model_with_no_price_stops_the_stage_with_an_alert(db: Engine) -> None:
    with Session(bind=db) as s:
        events(s, 2)
        fake = FakeLlm()
        report = runner.run(s, settings=settings(llm_price_input_per_mtok=None, llm_price_output_per_mtok=None), caller=fake)
        assert fake.calls == [] and "no pricing" in (report.note or "")
        assert "no pricing" in s.execute(select(Alert.message)).scalar_one()
        with pytest.raises(NoPricing):
            Budget(1, 1).estimate(probe_model("test/unpriced"), 100, 100)


def test_a_call_that_comes_back_unpriced_stops_the_stage_after_logging_it(db: Engine) -> None:
    from regthreads.extract.llm.client import LlmUsage
    from tests.llm_helpers import usage

    def unpriced(**kwargs: object) -> tuple[dict, LlmUsage]:  # type: ignore[type-arg]
        return payload(), usage(cost=None, source="none")

    with Session(bind=db) as s:
        events(s, 3)
        report = runner.run(s, settings=settings(), caller=unpriced)
        assert "no pricing" in (report.note or "") and report.counts["extracted"] == 0
        (call,) = llm_calls(s)
        assert call.cost_source == "none" and float(call.cost_usd) == 0.0


# --------------------------------------------------------------------------- switches and configuration
def test_the_stage_is_off_without_a_model_or_when_switched_off(db: Engine) -> None:
    with Session(bind=db) as s:
        events(s)
        fake = FakeLlm()
        no_model = runner.run(s, settings=settings(llm_model=""), caller=fake)
        assert no_model.skipped and no_model.note == "LLM_MODEL is not set"
        features.set_enabled(s, "llm_extraction", False)
        switched = runner.run(s, settings=settings(), caller=fake)
        assert switched.skipped and switched.note is None and fake.calls == []


# --------------------------------------------------------------------------- dry run
def test_a_dry_run_shows_the_prompt_and_the_estimate_and_calls_nothing(db: Engine) -> None:
    with Session(bind=db) as s:
        events(s, 2)
        planned = runner.plan(s, settings(), limit=5)
        assert len(planned) == 2 and "Vocabulary (code — label):" in planned[0].system and "PA — Payment Aggregators" in planned[0].system
        assert all(p.estimate_usd and p.estimate_usd > 0 for p in planned)
        assert runner.estimated_usd(planned) == pytest.approx(sum(p.estimate_usd or 0 for p in planned))
        assert llm_calls(s) == []


def test_extract_llm_cli_dry_run(db: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    with Session(bind=db) as s:
        events(s, 1)
        s.commit()
    monkeypatch.setenv("LLM_MODEL", "test/model")
    monkeypatch.setenv("LLM_PRICE_INPUT_PER_MTOK", "1")
    monkeypatch.setenv("LLM_PRICE_OUTPUT_PER_MTOK", "2")
    from regthreads.settings import reset_settings_cache

    reset_settings_cache()
    try:
        result = CliRunner().invoke(app, ["extract", "llm", "--limit", "5", "--dry-run"])
    finally:
        reset_settings_cache()
    assert result.exit_code == 0, result.output
    assert "SYSTEM PROMPT" in result.output and "DOCUMENT TEXT" in result.output and "no call was made" in result.output
    assert "estimated total: $" in result.output
    with Session(bind=db) as s:
        assert llm_calls(s) == []


def test_extract_llm_cli_without_a_model_explains_itself(db: Engine) -> None:
    result = CliRunner().invoke(app, ["extract", "llm", "--dry-run"])
    assert result.exit_code == 2 and "LLM_MODEL is not set" in result.output
