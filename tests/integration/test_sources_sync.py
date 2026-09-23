"""`regthreads sources sync`: config/*.yaml -> database (§12 Phase 0, §13.4-8)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from regthreads.config_loader import load_config, sync_to_db
from regthreads.db.repo import companies as companies_repo
from regthreads.db.repo import entity_types as entity_types_repo
from regthreads.db.repo import sources as sources_repo

pytestmark = pytest.mark.integration


@pytest.fixture
def session(db_engine: Engine) -> Iterator[Session]:
    """A committed session over an empty registry, wiped again afterwards.

    The wipe runs **through this same session**, not a second connection. A separate connection
    deadlocks: pytest tears fixtures down in reverse creation order, so a second-connection TRUNCATE
    would fire while this session still holds row locks, and block until the test run is killed.

    Truncating is safe only because Phase 0 has no `events`, `raw_documents` or `fetch_runs` rows
    pointing at these tables; a later phase needs a different strategy.
    """
    s = Session(bind=db_engine)

    def wipe() -> None:
        for table in ("sources", "companies", "entity_types"):
            s.execute(text(f"truncate table {table} restart identity cascade"))
        s.commit()

    try:
        wipe()
        yield s
        s.commit()
    finally:
        try:
            wipe()
        finally:
            s.close()


def test_sync_loads_the_shipped_registries(
    session: Session, repo_root: Path
) -> None:
    report = sync_to_db(session, load_config(repo_root / "config"))
    session.commit()
    assert report.sources.inserted == 21
    assert report.companies.inserted == 19
    assert report.entity_types.inserted == 51
    assert report.sources.updated == 0


def test_sync_is_idempotent(session: Session, repo_root: Path) -> None:
    """§13.4-8: running a stage twice creates no new rows."""
    bundle = load_config(repo_root / "config")
    sync_to_db(session, bundle)
    session.commit()
    before = len(sources_repo.list_all(session))

    second = sync_to_db(session, bundle)
    session.commit()

    assert second.sources.inserted == 0
    assert second.companies.inserted == 0
    assert second.entity_types.inserted == 0
    assert second.sources.updated == before
    assert len(sources_repo.list_all(session)) == before


def test_sync_never_deletes_a_source_absent_from_the_yaml(
    session: Session, repo_root: Path
) -> None:
    """Finding F09: the registry is upsert-only, so foreign keys from events never dangle."""
    bundle = load_config(repo_root / "config")
    sync_to_db(session, bundle)
    session.commit()

    trimmed = bundle.model_copy(update={"sources": bundle.sources[:5]})
    sync_to_db(session, trimmed)
    session.commit()

    assert len(sources_repo.list_all(session)) == 21


def test_disabled_sources_survive_the_round_trip(
    session: Session, repo_root: Path
) -> None:
    """A-4/V8 and V9: the safety defaults must actually reach the database."""
    sync_to_db(session, load_config(repo_root / "config"))
    session.commit()

    enabled = {s.key for s in sources_repo.list_enabled(session)}
    for key in ("bse_announcements", "npci_netc", "npci_bbps", "editorial_moneycontrol"):
        assert key not in enabled
    for key in ("reddit_indiainvestments", "reddit_fintech", "reddit_developersindia"):
        assert key not in enabled, "robots.txt forbids Reddit; the flag must survive the round trip"

    assert companies_repo.get_by_key(session, "groww") is not None
    with_codes = {c.key for c in companies_repo.list_with_scrip_codes(session)}
    assert "groww" not in with_codes
    assert "paytm" in with_codes


def test_entity_parents_are_set_after_the_two_pass_insert(
    session: Session, repo_root: Path
) -> None:
    """The self-FK means children cannot be inserted before parents; the second pass fills them in."""
    sync_to_db(session, load_config(repo_root / "config"))
    session.commit()

    by_code = {e.code: e for e in entity_types_repo.list_all(session)}
    assert by_code["PA"].parent_code == "PSO"
    assert by_code["NBFC_MFI"].parent_code == "NBFC"
    assert by_code["RE_ALL"].parent_code is None
    assert entity_types_repo.codes(session) >= {"PA", "TPAP", "NBFC", "PSP_BANK"}


def test_sync_does_not_clear_robots_allowed(
    session: Session, repo_root: Path, db_engine: Engine
) -> None:
    """`robots_allowed` is discovered at fetch time (§4.2); a sync from YAML must not wipe it."""
    bundle = load_config(repo_root / "config")
    sync_to_db(session, bundle)
    session.commit()
    with db_engine.begin() as conn:
        conn.execute(text("update sources set robots_allowed = true where key = 'rbi_notifications'"))

    sync_to_db(session, bundle)
    session.commit()

    source = sources_repo.get_by_key(session, "rbi_notifications")
    assert source is not None
    assert source.robots_allowed is True


def test_changing_a_value_updates_rather_than_duplicates(
    session: Session, repo_root: Path
) -> None:
    bundle = load_config(repo_root / "config")
    sync_to_db(session, bundle)
    session.commit()

    changed = bundle.sources[0].model_copy(update={"cadence_minutes": 999})
    sync_to_db(session, bundle.model_copy(update={"sources": [changed, *bundle.sources[1:]]}))
    session.commit()

    source = sources_repo.get_by_key(session, changed.key)
    assert source is not None
    assert source.cadence_minutes == 999
    assert len(sources_repo.list_all(session)) == 21


def test_sync_does_not_clear_a_live_degraded_until(
    session: Session, repo_root: Path, db_engine: Engine
) -> None:
    """§4.2 writes the circuit breaker into `sources.config`, which §4.4 also fills from YAML.

    A wholesale `config = excluded.config` erases a breaker that tripped ten minutes ago, silently
    bringing a degraded source back. The YAML keys must still update.
    """
    bundle = load_config(repo_root / "config")
    sync_to_db(session, bundle)
    session.commit()
    with db_engine.begin() as conn:
        conn.execute(
            text(
                "update sources set config = config || '{\"degraded_until\": \"2026-09-20T12:00:00Z\"}'::jsonb "
                "where key = 'rbi_notifications'"
            )
        )

    sync_to_db(session, bundle)
    session.commit()

    source = sources_repo.get_by_key(session, "rbi_notifications")
    assert source is not None
    assert source.config["degraded_until"] == "2026-09-20T12:00:00Z"
    assert "pdf_link_selector" in source.config, "the YAML keys must still be synced"


def test_sync_updates_a_changed_yaml_config_key(
    session: Session, repo_root: Path
) -> None:
    """Preserving runtime keys must not stop the file being authoritative for its own keys."""
    bundle = load_config(repo_root / "config")
    sync_to_db(session, bundle)
    session.commit()

    target = next(s for s in bundle.sources if s.key == "rbi_notifications")
    changed = target.model_copy(update={"config": {**target.config, "pdf_link_selector": "a.new"}})
    others = [s for s in bundle.sources if s.key != "rbi_notifications"]
    sync_to_db(session, bundle.model_copy(update={"sources": [changed, *others]}))
    session.commit()

    source = sources_repo.get_by_key(session, "rbi_notifications")
    assert source is not None
    assert source.config["pdf_link_selector"] == "a.new"
