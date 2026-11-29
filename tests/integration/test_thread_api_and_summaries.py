"""Thread and link endpoints (§7), thread summaries (§5.7), and the UI thread page on real pipeline data."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from regthreads import features, pipeline
from regthreads.api.app import create_app
from regthreads.db.models import (
    Alert,
    AlertKind,
    ChangeType,
    DocKind,
    EffectiveDateKind,
    Event,
    EventLink,
    ExtractionStatus,
    LinkOrigin,
    LinkType,
    LlmCall,
    Thread,
)
from regthreads.db.repo import citations as citations_repo
from regthreads.extract.llm import thread_summary
from regthreads.fetch.http import PoliteClient
from regthreads.link import threads as th
from regthreads.settings import reset_settings_cache
from tests.integration.conftest import SessionFactory
from tests.integration.factories import make_event, make_source
from tests.integration.test_phase1_pipeline import FakeSites, fetch_all
from tests.llm_helpers import FakeLlm, settings

pytestmark = pytest.mark.integration

KEY = "unit-test-key-0123456789"
BASE = dt.datetime(2026, 9, 1, 6, 0, tzinfo=dt.UTC)


def fact(s: Session, source: object, title: str, day: int, **kw: object) -> Event:
    kw.setdefault("status", ExtractionStatus.RULES_DONE)
    return make_event(s, source, title=title, published_at=BASE + dt.timedelta(days=day), **kw)  # type: ignore[arg-type]


def link(s: Session, a: Event, b: Event, kind: LinkType = LinkType.CITES, conf: float = 0.95) -> None:
    citations_repo.upsert_link(s, a.id, b.id, kind, conf, LinkOrigin.RULE, {})


@pytest.fixture
def story(clean_db: Engine) -> Iterator[dict[str, Any]]:
    with Session(bind=clean_db) as s:
        rbi, sebi = make_source(s), make_source(s, "sebi_rss", issuer="SEBI")
        root = fact(s, rbi, "Original circular", 0, effective_date=dt.date(2026, 11, 1), effective_date_kind=EffectiveDateKind.EXPLICIT)
        ext = fact(s, rbi, "Extension", 10, change_type=ChangeType.EXTENSION, effective_date=dt.date(2027, 1, 1), effective_date_kind=EffectiveDateKind.EXPLICIT)  # fmt: skip
        sebi_doc = fact(s, sebi, "SEBI follow-up", 12)
        lonely = fact(s, rbi, "Standalone", 20)
        link(s, ext, root, LinkType.EXTENDS)
        link(s, sebi_doc, ext)
        th.run(s)
        ids = {k: v.id for k, v in {"root": root, "ext": ext, "sebi": sebi_doc, "lonely": lonely}.items()}
        thread = s.get(Thread, root.thread_id)
        assert thread is not None
        ids["thread"] = thread.id
        s.commit()
    yield ids


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("API_KEY", KEY)
    reset_settings_cache()
    yield TestClient(create_app())
    reset_settings_cache()


AUTH = {"X-API-Key": KEY}


# --------------------------------------------------------------------------- reads
def test_the_thread_list_is_newest_activity_first_and_filterable(story: dict[str, Any], client: TestClient) -> None:
    body = client.get("/api/v1/threads").json()
    assert [t["title"] for t in body["items"]] == ["Standalone", "Original circular"] and body["next_cursor"] is None
    story_row = body["items"][1]
    assert story_row["member_count"] == 3 and story_row["issuers"] == ["RBI", "SEBI"] and story_row["status"] == "open"
    assert story_row["current_effective_date"] == "2027-01-01"
    assert [t["title"] for t in client.get("/api/v1/threads", params={"min_members": 2}).json()["items"]] == ["Original circular"]
    assert [t["title"] for t in client.get("/api/v1/threads", params={"issuer": "SEBI"}).json()["items"]] == ["Original circular"]
    assert client.get("/api/v1/threads", params={"status": "settled"}).json()["items"] == []
    assert client.get("/api/v1/threads", params={"since": "2026-12-01"}).json()["items"] == []


def test_thread_pagination_walks_every_thread_once(story: dict[str, Any], client: TestClient) -> None:
    first = client.get("/api/v1/threads", params={"page_size": 1}).json()
    assert len(first["items"]) == 1 and first["next_cursor"]
    second = client.get("/api/v1/threads", params={"page_size": 1, "cursor": first["next_cursor"]}).json()
    assert second["next_cursor"] is None and first["items"][0]["id"] != second["items"][0]["id"]
    assert client.get("/api/v1/threads", params={"cursor": "junk"}).json()["error"]["code"] == "invalid_cursor"
    assert client.get("/api/v1/threads", params={"status": "weird"}).status_code == 400


def test_thread_detail_has_members_roles_the_date_setter_and_derived_history(story: dict[str, Any], client: TestClient) -> None:
    d = client.get(f"/api/v1/threads/{story['thread']}").json()
    assert d["root"]["title"] == "Original circular"
    assert [(m["event"]["title"], m["role"]) for m in d["members"]] == [
        ("Original circular", "root"), ("Extension", "extension"), ("SEBI follow-up", "related"),
    ]  # fmt: skip
    setter = [m["event"]["title"] for m in d["members"] if m["sets_current_date"]]
    assert setter == ["Extension"]
    assert d["members"][1]["attached_via"] == {"link_type": "extends", "confidence": pytest.approx(0.95)}
    assert d["members"][0]["attached_via"] is None
    assert [h["date"] for h in d["effective_date_history"]] == ["2026-11-01", "2027-01-01"]  # derived (F074/F079)
    assert d["effective_date_history"][1]["set_by_event_id"] == str(story["ext"])


@pytest.mark.parametrize("ident", ["00000000-0000-0000-0000-000000000000", "not-a-uuid"])
def test_unknown_threads_are_404(client: TestClient, clean_db: Engine, ident: str) -> None:
    assert client.get(f"/api/v1/threads/{ident}").status_code == 404


# --------------------------------------------------------------------------- auth
@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", "/api/v1/links", {"src_event_id": "00000000-0000-0000-0000-000000000001", "dst_event_id": "00000000-0000-0000-0000-000000000002", "link_type": "cites"}),
        ("DELETE", "/api/v1/links/1", None),
        ("POST", "/api/v1/threads/00000000-0000-0000-0000-000000000001/split", {"event_ids": []}),
    ],
)
def test_writes_need_the_right_key(client: TestClient, clean_db: Engine, method: str, path: str, body: Any) -> None:
    for headers in ({}, {"X-API-Key": "wrong"}, {"X-API-Key": KEY + "x"}, {"X-API-Key": ""}):
        r = client.request(method, path, json=body, headers=headers)
        assert r.status_code == 401 and r.json()["error"]["code"] == "unauthorized", headers
    assert client.request(method, path, json=body, headers=AUTH).status_code != 401


@pytest.mark.parametrize("configured", ["", "change-me-32-random-bytes"])
def test_with_no_key_configured_writes_are_refused_not_open(
    monkeypatch: pytest.MonkeyPatch, clean_db: Engine, configured: str
) -> None:
    monkeypatch.setenv("API_KEY", configured)
    reset_settings_cache()
    try:
        c = TestClient(create_app())
        for headers in ({}, {"X-API-Key": configured}, {"X-API-Key": "anything"}):
            r = c.delete("/api/v1/links/1", headers=headers)
            assert r.status_code == 401 and r.json()["error"]["code"] == "api_key_not_configured"
        assert c.get("/api/v1/threads").status_code == 200  # reads stay open
    finally:
        reset_settings_cache()


def test_the_key_is_compared_in_constant_time() -> None:
    import inspect

    from regthreads.api import v1_threads

    assert "hmac.compare_digest" in inspect.getsource(v1_threads.require_write_key)


# --------------------------------------------------------------------------- writes
def test_creating_a_link_validates_and_threads_both_events(story: dict[str, Any], client: TestClient, clean_db: Engine) -> None:
    body = {"src_event_id": str(story["lonely"]), "dst_event_id": str(story["root"]), "link_type": "clarifies", "confidence": 0.9, "note": "manual"}
    r = client.post("/api/v1/links", json=body, headers=AUTH)
    assert r.status_code == 201
    out = r.json()
    assert (out["link_type"], out["origin"], out["evidence"]) == ("clarifies", "manual", {"note": "manual"})
    with Session(bind=clean_db) as s:
        lonely = s.get(Event, story["lonely"])
        assert lonely is not None and lonely.thread_id == story["thread"]  # §7: thread assignment for both events
        assert s.execute(select(func.count()).select_from(Thread)).scalar_one() == 1  # the old standalone thread is gone
    again = client.post("/api/v1/links", json=body, headers=AUTH)
    assert again.status_code == 200 and again.json()["id"] == out["id"]  # the same edge is not duplicated


@pytest.mark.parametrize(
    ("change", "status", "code"),
    [
        ({"dst_event_id": "SAME"}, 400, "invalid_parameter"),
        ({"link_type": "explodes"}, 400, "invalid_parameter"),
        ({"confidence": 1.5}, 400, "invalid_parameter"),
        ({"dst_event_id": "00000000-0000-0000-0000-000000000009"}, 404, "not_found"),
    ],
)
def test_link_creation_errors(story: dict[str, Any], client: TestClient, change: dict[str, Any], status: int, code: str) -> None:
    body: dict[str, Any] = {"src_event_id": str(story["lonely"]), "dst_event_id": str(story["root"]), "link_type": "cites"}
    body.update({k: (body["src_event_id"] if v == "SAME" else v) for k, v in change.items()})
    r = client.post("/api/v1/links", json=body, headers=AUTH)
    assert r.status_code == status and r.json()["error"]["code"] == code


def test_deleting_a_link_rebuilds_the_affected_thread(story: dict[str, Any], client: TestClient, clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        link_id = s.execute(select(EventLink.id).where(EventLink.src_event_id == story["ext"], EventLink.dst_event_id == story["root"])).scalar_one()
    assert client.delete(f"/api/v1/links/{link_id}", headers=AUTH).status_code == 204
    with Session(bind=clean_db) as s:
        root, ext, sebi = (s.get(Event, story[k]) for k in ("root", "ext", "sebi"))
        assert root and ext and sebi and root.thread_id != ext.thread_id and ext.thread_id == sebi.thread_id
        t = s.get(Thread, root.thread_id)
        assert t is not None and t.member_count == 1 and t.current_effective_date == dt.date(2026, 11, 1)
    assert client.delete(f"/api/v1/links/{link_id}", headers=AUTH).status_code == 404


def test_splitting_via_the_api(story: dict[str, Any], client: TestClient, clean_db: Engine) -> None:
    r = client.post(f"/api/v1/threads/{story['thread']}/split", json={"event_ids": [str(story["ext"]), str(story["sebi"])]}, headers=AUTH)
    assert r.status_code == 201
    new = r.json()
    assert new["root"]["title"] == "Extension" and new["id"] != str(story["thread"]) and new["member_count"] == 2
    assert client.get(f"/api/v1/threads/{story['thread']}").json()["member_count"] == 1
    bad = client.post(f"/api/v1/threads/{story['thread']}/split", json={"event_ids": []}, headers=AUTH)
    assert bad.status_code == 400 and "no fact event" in bad.json()["error"]["message"]
    missing = client.post("/api/v1/threads/00000000-0000-0000-0000-000000000001/split", json={"event_ids": []}, headers=AUTH)
    assert missing.status_code == 404


# --------------------------------------------------------------------------- thread summaries (§5.7)
SUMMARY = {"title": "T", "summary": "The deadline moved from 1 November to 1 January.", "current_state": "Open.", "open_questions": []}


def test_a_stale_thread_is_summarised_once_per_day(story: dict[str, Any], clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        fake = FakeLlm(SUMMARY)
        cfg = settings()
        report = thread_summary.run(s, settings=cfg, caller=fake)
        assert report.counts == {"summarised": 2, "invalid": 0, "errors": 0}
        t = s.get(Thread, story["thread"])
        assert t is not None
        assert (t.summary, t.summary_stale, t.summary_version) == (SUMMARY["summary"], False, 1)
        assert t.title == "Original circular"  # the title stays the root's
        sent = fake.calls[0]
        assert sent["purpose"] == "thread_summary" and "[root]" in sent["user_block"] and "[extension]" in sent["user_block"]
        assert "current effective date: 2027-01-01" in sent["user_block"]
        calls = list(s.execute(select(LlmCall).where(LlmCall.purpose == "thread_summary")).scalars())
        assert len(calls) == 2 and all(c.thread_id and c.status == "ok" for c in calls)
        assert thread_summary.run(s, settings=cfg, caller=fake).counts["summarised"] == 0  # nothing is stale
        # a change makes it stale again, but not before tomorrow
        t.summary_stale = True
        s.flush()
        assert thread_summary.run(s, settings=cfg, caller=fake).counts["summarised"] == 0
        tomorrow = dt.datetime.now(dt.UTC) + dt.timedelta(days=1)
        assert thread_summary.run(s, settings=cfg, caller=fake, now=tomorrow).counts["summarised"] == 1
        assert s.get(Thread, story["thread"]).summary_version == 2  # type: ignore[union-attr]


def test_multi_issuer_threads_are_summarised_first(story: dict[str, Any], clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        fake = FakeLlm(SUMMARY)
        thread_summary.run(s, settings=settings(), caller=fake, limit=1)
        first = s.execute(select(Thread).where(Thread.summary.is_not(None))).scalar_one()
        assert first.id == story["thread"]  # RBI+SEBI, although "Standalone" is newer


def test_the_summary_stage_is_budgeted_logged_and_switchable(story: dict[str, Any], clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        fake = FakeLlm(SUMMARY)
        capped = thread_summary.run(s, settings=settings(llm_daily_budget_usd=0.0), caller=fake)
        assert fake.calls == [] and capped.note == "budget exhausted"
        assert s.execute(select(func.count()).select_from(Alert).where(Alert.kind == AlertKind.BUDGET)).scalar_one() == 1
        invalid = thread_summary.run(s, settings=settings(), caller=FakeLlm({"title": "x"}))
        assert invalid.counts["invalid"] == 2 and invalid.counts["summarised"] == 0
        statuses = {c.status for c in s.execute(select(LlmCall)).scalars()}
        assert statuses == {"schema_invalid"}  # logged, and counts as today's attempt
        assert thread_summary.run(s, settings=settings(), caller=fake).counts["summarised"] == 0
        features.set_enabled(s, "thread_summaries", False)
        assert thread_summary.run(s, settings=settings(), caller=fake).skipped
        assert thread_summary.run(s, settings=settings(llm_model=""), caller=fake).skipped


# --------------------------------------------------------------------------- the UI on pipeline-built data
def test_the_thread_page_renders_a_thread_built_by_the_real_stages(
    synced_db: Engine, factory: SessionFactory, tmp_path: Path
) -> None:
    sites = FakeSites()
    pc = PoliteClient(contact_email="t@example.invalid", transport=httpx.MockTransport(sites), sleep=lambda s: None)
    fetch_all(pc, tmp_path, factory)
    report = pipeline.tick(data_dir=tmp_path, session_factory=factory, settings=settings(llm_model=""))
    assert report.ok and "thread" in report.ran, report.errors
    with Session(bind=synced_db) as s:
        # the synthetic index-only circulars each cite RBI/2026-2027/269: one thread of many members
        big = s.execute(select(Thread).order_by(Thread.member_count.desc())).scalars().first()
        assert big is not None and big.member_count >= 5
        root = s.get(Event, big.root_event_id)
        members = list(s.execute(select(Event).where(Event.thread_id == big.id)).scalars())
        # the root is the earliest-published addressed member (F082), not the document the others cite
        assert root is not None and root.published_at == min(e.published_at for e in members)
        # give the story a moved deadline so the page has something to say
        late = s.execute(select(Event).where(Event.thread_id == big.id, Event.id != big.root_event_id).limit(1)).scalar_one()
        root.effective_date, root.effective_date_kind = dt.date.today() + dt.timedelta(days=10), EffectiveDateKind.EXPLICIT
        late.change_type, late.effective_date = ChangeType.EXTENSION, dt.date.today() + dt.timedelta(days=40)
        late.effective_date_kind, late.doc_kind = EffectiveDateKind.EXPLICIT, DocKind.CIRCULAR
        s.commit()
        th.recompute(s, big.id, th.load_linking().threads)
        s.commit()
        thread_id, late_title = big.id, late.title
    page = TestClient(create_app()).get(f"/threads/{thread_id}")
    assert page.status_code == 200
    html = page.text
    assert "Original document" in html  # the root's role
    assert "Sets the current date" in html  # the member that moved it
    assert "Moved from" in html  # the root's own date differs from the current one
    assert late_title.split(" (")[0][:20] in html


def test_the_tick_through_embed_link_and_thread_is_idempotent(
    synced_db: Engine, factory: SessionFactory, tmp_path: Path
) -> None:
    from tests.embed_helpers import FakeEmbedder
    from tests.integration.test_phase1_pipeline import counts

    sites = FakeSites()
    pc = PoliteClient(contact_email="t@example.invalid", transport=httpx.MockTransport(sites), sleep=lambda s: None)
    fetch_all(pc, tmp_path, factory)
    fake_llm, embedder, cfg = FakeLlm(), FakeEmbedder(), settings(llm_daily_budget_usd=50.0)

    def tick() -> pipeline.TickReport:
        return pipeline.tick(data_dir=tmp_path, session_factory=factory, settings=cfg, llm_caller=fake_llm, llm_limit=500, embedder=embedder)

    first = tick()
    assert first.ok, first.errors
    assert first.ran == [
        "parse", "extract_rules", "extract_llm", "embed", "link_citations", "link_companies", "announcement_pairing",
        "similarity_links", "thread", "thread_summary",
    ]  # fmt: skip

    def state() -> tuple[Any, ...]:
        with Session(bind=synced_db) as s:
            rows = s.execute(
                select(Thread.id, Thread.root_event_id, Thread.member_count, Thread.current_effective_date, Thread.summary,
                       Thread.summary_stale, Thread.summary_version, Thread.updated_at).order_by(Thread.id)
            ).all()  # fmt: skip
            return (
                [tuple(r) for r in rows],
                s.execute(select(Event.id, Event.thread_id, Event.updated_at).order_by(Event.id)).all(),
                s.execute(select(func.count()).select_from(LlmCall)).scalar_one(),
                s.execute(select(func.count()).select_from(EventLink)).scalar_one(),
                s.execute(select(func.count()).select_from(Alert)).scalar_one(),
                counts(synced_db),
            )

    before = state()
    assert before[0], "the pipeline built no threads"
    second = tick()
    assert second.ok, second.errors
    assert state() == before  # no new rows, no thread changed, no new model call
    assert len(fake_llm.calls) == before[2]
