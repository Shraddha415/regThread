"""Feature switches: registry, persistence in `pipeline_state`, and every stage honouring its switch."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from sqlalchemy import Engine, func, select, text
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from regthreads import features, pipeline
from regthreads.cli import app
from regthreads.db.models import Event, ExtractionStatus, PipelineState
from regthreads.db.repo import features as features_repo
from regthreads.extract.rules import runner as rules_runner
from regthreads.fetch.http import PoliteClient
from regthreads.fetch.service import fetch_source
from regthreads.link import citations
from regthreads.parse import runner as parse_runner
from tests.integration.conftest import SessionFactory
from tests.integration.factories import make_event, make_raw, make_source

pytestmark = pytest.mark.integration


def test_the_registry_describes_every_switch_in_plain_english() -> None:
    keys = [f.key for f in features.REGISTRY]
    assert keys == [
        "fetch", "parse", "extract_rules", "link_citations", "ocr", "llm_extraction", "relevance_gate",
        "embeddings", "similarity_links", "announcement_pairing", "threading", "thread_summaries",
        "news_layer", "community_layer", "company_layer", "digest", "digest_email", "digest_telegram",
        "atom_feed", "guided_tour", "health_checks", "alerts_email", "alerts_telegram", "prune", "backfill",
    ]  # fmt: skip
    for feature in features.REGISTRY:
        assert feature.label and feature.description and not feature.description.endswith("..")
        # a fresh install does everything, except the one thing that spends money and hammers sites
        assert feature.default is (feature.key != "backfill")


def test_unknown_keys_are_refused(clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        with pytest.raises(features.UnknownFeature, match="unknown feature 'nope'"):
            features.is_enabled(s, "nope")
        with pytest.raises(features.UnknownFeature):
            features.set_enabled(s, "nope", False)


def test_a_switch_persists_in_one_pipeline_state_row_and_merges(clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        assert features.is_enabled(s, "parse") is True
        features.set_enabled(s, "parse", False)
        features.set_enabled(s, "fetch", False)
        features.set_enabled(s, "parse", True)
        s.commit()
    with Session(bind=clean_db) as s:
        assert features_repo.overrides(s) == {"parse": True, "fetch": False}
        assert [(f.key, on) for f, on in features.listing(s)] == [
            ("fetch", False),
            ("parse", True),
            ("extract_rules", True),
            ("link_citations", True),
            ("ocr", True),
            ("llm_extraction", True),
            ("relevance_gate", True),
            ("embeddings", True),
            ("similarity_links", True),
            ("announcement_pairing", True),
            ("threading", True),
            ("thread_summaries", True),
            ("news_layer", True),
            ("community_layer", True),
            ("company_layer", True),
            ("digest", True),
            ("digest_email", True),
            ("digest_telegram", True),
            ("atom_feed", True),
            ("guided_tour", True),
            ("health_checks", True),
            ("alerts_email", True),
            ("alerts_telegram", True),
            ("prune", True),
            ("backfill", False),
        ]
        rows = s.execute(select(func.count()).select_from(PipelineState).where(PipelineState.key == "features")).scalar_one()
        assert rows == 1


def test_a_stage_that_is_off_skips_cleanly_and_the_tick_says_so(
    clean_db: Engine, factory: SessionFactory, tmp_path: Path
) -> None:
    stages = ["parse", "extract_rules", "extract_llm", "embed", "link_citations", "link_companies",
              "announcement_pairing", "similarity_links", "thread", "thread_summary"]  # fmt: skip
    with factory() as s:
        for feature in features.REGISTRY:
            features.set_enabled(s, feature.key, False)
    report = pipeline.tick(data_dir=tmp_path, session_factory=factory)
    assert report.ok and report.ran == []
    assert report.lines() == [f"{name}: skipped (switched off)" for name in stages]
    with factory() as s:
        features.set_enabled(s, "extract_rules", True)
    assert pipeline.tick(data_dir=tmp_path, session_factory=factory).ran == ["extract_rules"]


def test_each_stage_function_honours_its_own_switch(clean_db: Engine, tmp_path: Path) -> None:
    with Session(bind=clean_db) as s:
        source = make_source(s)
        raw = make_raw(s, source, None, storage_path="raw/zz/missing.html")
        make_event(s, source, raw=raw)
        for key in ("fetch", "parse", "extract_rules", "link_citations"):
            features.set_enabled(s, key, False)
        s.commit()

        assert parse_runner.run(s, data_dir=tmp_path).report.skipped
        assert rules_runner.run(s).skipped
        assert citations.run(s).skipped
        assert citations.resolve_pending(s).skipped
        # nothing moved: the document still has no text, no attempt was recorded, the event is still pending
        s.refresh(raw)
        assert raw.parse_attempts == 0 and raw.text is None
        assert s.execute(select(Event.extraction_status)).scalar_one() == ExtractionStatus.PENDING

        client = PoliteClient(
            contact_email="t@example.invalid",
            transport=httpx.MockTransport(lambda r: pytest.fail(f"a switched-off fetch requested {r.url}")),
            sleep=lambda s_: None,
        )
        assert fetch_source("rbi_notifications", client=client, data_dir=tmp_path, session_factory=lambda: _same(s)).status == "switched_off"


class _same:
    """Adapts an open session to the session-factory protocol without closing it."""

    def __init__(self, s: Session) -> None:
        self.s = s

    def __enter__(self) -> Session:
        return self.s

    def __exit__(self, *exc: object) -> None:
        return None


def test_a_disabled_source_is_never_fetched_even_by_name(clean_db: Engine, tmp_path: Path) -> None:
    """BSE ships `enabled: false` (V8); naming it on the command line must not override that."""
    with Session(bind=clean_db) as s:
        make_source(s, "bse_announcements", issuer="BSE", enabled=False)
        s.commit()
        report = fetch_source(
            "bse_announcements",
            client=PoliteClient(
                contact_email="t@example.invalid",
                transport=httpx.MockTransport(lambda r: pytest.fail("a disabled source was fetched")),
            ),
            data_dir=tmp_path,
            session_factory=lambda: _same(s),
        )
    assert report.status == "disabled"


def test_an_unknown_source_is_an_error_not_a_silent_no_op(clean_db: Engine, tmp_path: Path) -> None:
    with Session(bind=clean_db) as s, pytest.raises(LookupError, match="sources sync"):
        fetch_source("nope", client=PoliteClient(contact_email="t@example.invalid"), data_dir=tmp_path, session_factory=lambda: _same(s))


# --------------------------------------------------------------------------- the CLI
def test_cli_list_enable_disable_round_trip(clean_db: Engine) -> None:
    runner = CliRunner()
    listed = runner.invoke(app, ["features", "list"])
    assert listed.exit_code == 0, listed.output
    assert listed.output.count("on ") >= 4 and "Collect from sources" in listed.output

    off = runner.invoke(app, ["features", "disable", "extract_rules"])
    assert off.exit_code == 0 and "extract_rules: off" in off.output
    assert any(line.startswith("off") and "extract_rules" in line for line in runner.invoke(app, ["features", "list"]).output.splitlines())

    on = runner.invoke(app, ["features", "enable", "extract_rules"])
    assert on.exit_code == 0 and "extract_rules: on" in on.output

    bad = runner.invoke(app, ["features", "enable", "telepathy"])
    assert bad.exit_code == 2
    assert "unknown feature 'telepathy'" in bad.output


def test_pipeline_tick_cli_reports_the_stages_that_ran(clean_db: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    from regthreads.settings import reset_settings_cache

    reset_settings_cache()
    try:
        result = CliRunner().invoke(app, ["pipeline", "tick"])
    finally:
        reset_settings_cache()
    assert result.exit_code == 0, result.output
    assert "parse: parsed=0, failed=0, dropped=0" in result.output
    assert "extract_rules: nothing to do" in result.output or "extract_rules: extracted=0" in result.output
    with Session(bind=clean_db) as s:
        assert s.execute(text("select value->'stages' ? 'parse' from pipeline_state where key='pipeline.tick'")).scalar_one()
