"""Embeddings, hybrid search, pairing, similarity and the extra §6.1 edges - all with a fake embedder."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from regthreads import features
from regthreads.api.app import create_app
from regthreads.db.models import (
    DocKind,
    Event,
    EventEmbedding,
    EventLink,
    ExtractionStatus,
    LinkType,
    SourceType,
    Vertical,
)
from regthreads.db.repo import embeddings as embeddings_repo
from regthreads.embed import model, runner
from regthreads.link import citations, pairing, similarity
from tests.embed_helpers import FakeEmbedder, at_cosine, axis
from tests.integration.factories import make_event, make_source

pytestmark = pytest.mark.integration

BASE = dt.datetime(2026, 9, 10, 6, 0, tzinfo=dt.UTC)
DONE = ExtractionStatus.RULES_DONE


def ev(s: Session, source: object, title: str, day: float = 0, **kw: object) -> Event:
    kw.setdefault("status", DONE)
    return make_event(s, source, title=title, published_at=BASE + dt.timedelta(days=day), **kw)  # type: ignore[arg-type]


def edges(s: Session) -> list[tuple[str, float]]:
    return [(link.link_type.value, round(link.confidence, 3)) for link in s.execute(select(EventLink).order_by(EventLink.id)).scalars()]


@pytest.fixture(autouse=True)
def no_real_model() -> Iterator[None]:
    """Nothing in this file may reach for the real embedder."""
    model.set_query_embedder(None)
    yield
    model.set_query_embedder()


# --------------------------------------------------------------------------- the embed stage
def test_embeddings_are_written_once_with_384_dimensions(clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        source = make_source(s)
        a, b = ev(s, source, "First", summary="About UPI limits."), ev(s, source, "Second", 1)
        ev(s, source, "Not yet extracted", 2, status=ExtractionStatus.PENDING)
        fake = FakeEmbedder()
        assert runner.run(s, embedder=fake).counts == {"embedded": 2}
        assert embeddings_repo.count(s) == 2 and {e.id for e, _ in embeddings_repo.pending(s, 10)} == set()
        row = s.get(EventEmbedding, a.id)
        assert row is not None and len(row.embedding) == 384 and row.model == "fake/embedder"
        assert fake.documents[0] == "First\nAbout UPI limits."  # §6.5: title + summary
        assert runner.run(s, embedder=fake).counts == {"embedded": 0}  # idempotent
        assert len(fake.documents) == 2 and b.id


def test_without_the_model_the_stage_skips_cleanly_with_a_reason(clean_db: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner, "load_embedder", lambda settings=None: None)
    with Session(bind=clean_db) as s:
        ev(s, make_source(s), "Waiting")
        report = runner.run(s)
        assert report.skipped and "embedding model not available" in (report.note or "")
        assert report.summary().startswith("embed: skipped (embedding model not available")
        assert embeddings_repo.count(s) == 0
        features.set_enabled(s, "embeddings", False)
        assert runner.run(s, embedder=FakeEmbedder()).skipped  # the switch


def test_a_tick_without_the_model_still_runs_every_other_stage(clean_db: Engine, factory, tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    from regthreads import pipeline

    monkeypatch.setattr(runner, "load_embedder", lambda settings=None: None)
    with Session(bind=clean_db) as s:
        ev(s, make_source(s), "A fact event")
        s.commit()
    report = pipeline.tick(data_dir=tmp_path, session_factory=factory)
    assert report.ok, report.errors
    assert "embed: skipped (embedding model not available" in " ".join(report.lines())
    assert "thread" in report.ran and "link_citations" in report.ran
    with Session(bind=clean_db) as s:
        assert s.execute(select(func.count()).select_from(EventEmbedding)).scalar_one() == 0
        assert s.execute(select(Event.thread_id)).scalar_one() is not None  # it was threaded anyway


# --------------------------------------------------------------------------- similarity
def embedded(s: Session, mapping: dict[str, list[float]]) -> FakeEmbedder:
    fake = FakeEmbedder(mapping)
    runner.run(s, embedder=fake)
    return fake


def test_similar_edges_are_linear_in_the_cosine_and_stored_older_to_newer(clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        rbi = make_source(s)
        old, new, far = ev(s, rbi, "OLD doc", 0), ev(s, rbi, "NEW doc", 5), ev(s, rbi, "FAR doc", 6)
        embedded(s, {"OLD": axis(0), "NEW": at_cosine(0, 1, 0.875), "FAR": at_cosine(0, 2, 0.5)})
        assert similarity.run(s).counts == {"events": 3, "edges": 1}
        link = s.execute(select(EventLink)).scalar_one()
        assert (link.src_event_id, link.dst_event_id, link.link_type) == (old.id, new.id, LinkType.SIMILAR)  # older -> newer
        assert link.confidence == pytest.approx(0.50) and link.evidence["cosine"] == pytest.approx(0.875, abs=1e-3)
        assert link.origin.value == "embedding"
        assert similarity.run(s).counts == {"events": 0, "edges": 0}  # watermark; and
        assert s.execute(select(func.count()).select_from(EventLink)).scalar_one() == 1
        assert far.id


def test_a_pair_already_joined_by_a_rule_edge_gets_no_similar_edge(clean_db: Engine) -> None:
    from regthreads.db.models import LinkOrigin
    from regthreads.db.repo import citations as citations_repo

    with Session(bind=clean_db) as s:
        rbi = make_source(s)
        a, b = ev(s, rbi, "OLD doc", 0), ev(s, rbi, "NEW doc", 2)
        citations_repo.upsert_link(s, b.id, a.id, LinkType.CITES, 0.95, LinkOrigin.RULE, {})
        embedded(s, {"OLD": axis(0), "NEW": at_cosine(0, 1, 0.9)})
        assert similarity.run(s).counts["edges"] == 0 and edges(s) == [("cites", 0.95)]  # rule edges dominate


def test_only_neighbours_within_30_days_count(clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        rbi = make_source(s)
        ev(s, rbi, "OLD doc", 0), ev(s, rbi, "NEW doc", 45)
        embedded(s, {"OLD": axis(0), "NEW": at_cosine(0, 1, 0.9)})
        assert similarity.run(s).counts["edges"] == 0


def test_editorial_and_community_items_link_to_facts_at_their_own_thresholds(clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        rbi = make_source(s)
        editorial = make_source(s, "editorial_x", issuer="Pub", source_type=SourceType.EDITORIAL, is_fact_source=False)
        community = make_source(s, "reddit_x", issuer="r", source_type=SourceType.COMMUNITY, is_fact_source=False)
        fact = ev(s, rbi, "FACT doc", 0)
        story = ev(s, editorial, "STORY doc", 1, doc_kind=DocKind.ARTICLE)
        post = ev(s, community, "POST doc", 1, doc_kind=DocKind.POST)
        quiet = ev(s, editorial, "QUIET doc", 1, doc_kind=DocKind.ARTICLE)
        story.extraction_meta = {"light": {"mentions_issuers": ["RBI"]}}  # Phase 4: reports_on needs a shared mention
        s.flush()
        embedded(s, {"FACT": axis(0), "STORY": at_cosine(0, 1, 0.79), "POST": at_cosine(0, 2, 0.81), "QUIET": at_cosine(0, 3, 0.79)})
        similarity.run(s)
        got = {(link.src_event_id, link.dst_event_id): (link.link_type.value, link.confidence) for link in s.execute(select(EventLink)).scalars()}
        assert got[(story.id, fact.id)] == ("reports_on", pytest.approx(0.45))
        assert got[(post.id, fact.id)] == ("discusses", pytest.approx(0.35))
        assert (quiet.id, fact.id) not in got  # same closeness, but it names neither the issuer nor a company
        assert (story.id, post.id) not in got and (post.id, story.id) not in got  # two leaves never link


def test_the_similarity_switch(clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        features.set_enabled(s, "similarity_links", False)
        assert similarity.run(s).skipped


# --------------------------------------------------------------------------- pairing
def test_a_press_release_is_paired_by_reference_or_title(clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        rbi, sebi = make_source(s), make_source(s, "sebi_rss", issuer="SEBI")
        circular = ev(s, rbi, "Digital lending directions", 0, reference_number="RBI/2026-27/9")
        elsewhere = ev(s, sebi, "Digital lending directions", 0)  # another issuer
        stale = ev(s, rbi, "Digital lending directions", -10)  # outside the window
        by_ref = ev(s, rbi, "Statement on the week", 1, doc_kind=DocKind.PRESS_RELEASE, references_out=["RBI/2026-27/9"])
        by_title = ev(s, rbi, "RBI issues digital lending directions", 2, doc_kind=DocKind.PRESS_RELEASE)
        unrelated = ev(s, rbi, "Auction results", 1, doc_kind=DocKind.PRESS_RELEASE)
        report = pairing.run(s)
        assert report.counts == {"press_releases": 3, "announces": 2}
        found = {(link.src_event_id, link.dst_event_id): link for link in s.execute(select(EventLink)).scalars()}
        assert set(found) == {(by_ref.id, circular.id), (by_title.id, circular.id)}
        assert all(link.link_type == LinkType.ANNOUNCES and link.confidence == pytest.approx(0.85) for link in found.values())
        assert found[(by_ref.id, circular.id)].evidence["via"] == "reference" and found[(by_title.id, circular.id)].evidence["via"] == "title"
        assert pairing.run(s).counts == {"press_releases": 0, "announces": 0}  # idempotent via the watermark
        assert elsewhere.id and stale.id and unrelated.id


def test_pairing_picks_the_best_candidate_only(clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        rbi = make_source(s)
        weak = ev(s, rbi, "Digital lending and more words here today", 0)
        strong = ev(s, rbi, "Digital lending directions", 0.2)
        pr = ev(s, rbi, "Digital lending directions", 1, doc_kind=DocKind.PRESS_RELEASE)
        pairing.run(s)
        (link,) = s.execute(select(EventLink)).scalars().all()
        assert link.dst_event_id == strong.id and weak.id and pr.id


def test_pairing_switch(clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        features.set_enabled(s, "announcement_pairing", False)
        assert pairing.run(s).skipped


# --------------------------------------------------------------------------- extra §6.1 edges from citations
def with_alias(s: Session, e: Event, *aliases: str) -> Event:
    from regthreads.db.models import ReferenceAlias

    for a in aliases:
        s.add(ReferenceAlias(alias=a, event_id=e.id, kind="top_level"))
    s.flush()
    return e


def test_supersedes_implements_and_reports_on_come_from_resolved_citations(clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        rbi, npci = make_source(s), make_source(s, "npci_upi", issuer="NPCI")
        editorial = make_source(s, "editorial_x", issuer="Pub", source_type=SourceType.EDITORIAL, is_fact_source=False)
        old = with_alias(s, ev(s, rbi, "Old circular", 0), "RBI/2025-26/1")
        base = with_alias(s, ev(s, rbi, "Base circular", 1), "RBI/2025-26/2")
        ev(s, rbi, "New circular", 5, references_out=["RBI/2025-26/1"],
           extraction_meta={"supersedes": ["RBI/2025-26/1"], "citations": [{"ref": "RBI/2025-26/1", "issuer": "RBI"}]})  # fmt: skip
        ev(s, rbi, "Master Direction", 6, doc_kind=DocKind.MASTER_DIRECTION, references_out=["RBI/2025-26/2"],
           extraction_meta={"citations": [{"ref": "RBI/2025-26/2", "issuer": "RBI"}]})  # fmt: skip
        ev(s, npci, "NPCI circular", 7, references_out=["RBI/2025-26/2"])
        ev(s, editorial, "News story", 8, doc_kind=DocKind.ARTICLE, references_out=["RBI/2025-26/2"])
        citations.run(s)
        got = {(link.src_event_id, link.link_type.value): round(link.confidence, 2) for link in s.execute(select(EventLink)).scalars()}
        titles = {e.id: e.title for e in s.execute(select(Event)).scalars()}
        summary = sorted((titles[src], kind, conf) for (src, kind), conf in got.items())
        assert ("New circular", "cites", 0.95) in summary and ("New circular", "supersedes", 0.90) in summary
        assert ("Master Direction", "supersedes", 0.90) in summary  # a master document's cited list is its rescission list
        assert ("NPCI circular", "implements", 0.80) in summary and ("NPCI circular", "cites", 0.95) in summary
        assert ("News story", "reports_on", 0.65) in summary and ("News story", "cites", 0.95) not in summary
        assert old.id and base.id


def test_the_rules_stage_records_what_a_document_supersedes(clean_db: Engine) -> None:
    from regthreads.config_loader import load_config, sync_to_db
    from regthreads.db.repo import sources as sources_repo
    from regthreads.extract.rules import runner as rules_runner

    pad = "Background paragraph that pads the document past the header region. " * 12
    text = (
        "RBI/2026-2027/300\nSeptember 22, 2026\nAll Scheduled Commercial Banks\nMadam/Sir\n" + pad
        + "\nThis Direction is issued in supersession of RBI/2025-26/148 dated December 11, 2025 and the rest.\n"
    )  # fmt: skip
    with Session(bind=clean_db) as s:
        sync_to_db(s, load_config())
        source = sources_repo.get_by_key(s, "rbi_notifications")
        event = make_event(s, source, title="A direction", text=text)  # type: ignore[arg-type]
        rules_runner.run(s)
        s.refresh(event)
        assert event.extraction_meta["supersedes"] == ["RBI/2025-26/148"]


# --------------------------------------------------------------------------- hybrid search
@pytest.fixture
def api(clean_db: Engine) -> Iterator[tuple[TestClient, dict[str, Event]]]:
    with Session(bind=clean_db) as s:
        rbi = make_source(s)
        evs = {
            "keyword": ev(s, rbi, "Tokenisation rules for cards", 0, verticals=[Vertical.PAYMENTS], summary="card tokens"),
            "semantic": ev(s, rbi, "Stored credentials framework", 1, verticals=[Vertical.PAYMENTS], summary="card on file"),
            "both": ev(s, rbi, "Tokenisation of stored credentials", 2, verticals=[Vertical.LENDING]),
            "noise": ev(s, rbi, "Bank holidays list", 3),
        }
        s.commit()
        mapping = {"keyword": at_cosine(0, 3, 0.2), "Stored credentials framework": at_cosine(0, 1, 0.9),
                   "Tokenisation of stored": at_cosine(0, 2, 0.95), "Bank holidays": at_cosine(0, 4, 0.1)}  # fmt: skip
        model_fake = FakeEmbedder({**mapping, "tokenisation": axis(0)})
        runner.run(s, embedder=model_fake)
        s.commit()
    yield TestClient(create_app()), evs


def test_hybrid_search_fuses_keyword_and_vector_with_rrf(api, clean_db: Engine) -> None:  # type: ignore[no-untyped-def]
    client, _ = api
    model.set_query_embedder(FakeEmbedder({"tokenisation": axis(0)}))
    hits = client.get("/api/v1/search", params={"q": "tokenisation"}).json()["items"]
    by_title = {h["event"]["title"]: h for h in hits}
    assert by_title["Tokenisation of stored credentials"]["matched"] == "both"
    assert by_title["Tokenisation rules for cards"]["matched"] == "both" or by_title["Tokenisation rules for cards"]["matched"] == "fts"
    assert by_title["Stored credentials framework"]["matched"] == "vector"  # no keyword in it, found by meaning
    assert "Bank holidays list" not in by_title  # below the cosine floor: noise is not a match
    both = by_title["Tokenisation of stored credentials"]
    assert both["score"] > by_title["Stored credentials framework"]["score"]
    scores = [h["score"] for h in hits]
    assert scores == sorted(scores, reverse=True)


def test_rrf_scores_are_the_sum_of_reciprocal_ranks(api) -> None:  # type: ignore[no-untyped-def]
    client, _ = api
    model.set_query_embedder(FakeEmbedder({"tokenisation": axis(0)}))
    hits = client.get("/api/v1/search", params={"q": "tokenisation"}).json()["items"]
    allowed = {round(1 / 61 + 1 / 61, 6), round(1 / 61 + 1 / 62, 6), round(1 / 62 + 1 / 61, 6), round(1 / 62 + 1 / 62, 6),
               round(1 / 61, 6), round(1 / 62, 6), round(1 / 63, 6), round(1 / 61 + 1 / 63, 6), round(1 / 62 + 1 / 63, 6)}  # fmt: skip
    assert {round(h["score"], 6) for h in hits} <= allowed


def test_search_falls_back_to_keyword_only_without_embeddings_or_a_model(api, clean_db: Engine) -> None:  # type: ignore[no-untyped-def]
    client, _ = api
    model.set_query_embedder(None)  # no model on this machine
    hits = client.get("/api/v1/search", params={"q": "tokenisation"}).json()["items"]
    assert {h["matched"] for h in hits} == {"fts"} and "Stored credentials framework" not in {h["event"]["title"] for h in hits}
    assert hits[0]["score"] == pytest.approx(1 / 61)
    with Session(bind=clean_db) as s:
        s.execute(EventEmbedding.__table__.delete())
        s.commit()
    model.set_query_embedder(FakeEmbedder({"tokenisation": axis(0)}))  # a model but nothing embedded yet
    assert {h["matched"] for h in client.get("/api/v1/search", params={"q": "tokenisation"}).json()["items"]} == {"fts"}


def test_search_filters_apply_to_both_halves(api) -> None:  # type: ignore[no-untyped-def]
    client, _ = api
    model.set_query_embedder(FakeEmbedder({"tokenisation": axis(0)}))
    hits = client.get("/api/v1/search", params={"q": "tokenisation", "vertical": "lending"}).json()["items"]
    assert [h["event"]["title"] for h in hits] == ["Tokenisation of stored credentials"]


def test_the_query_is_embedded_as_a_query(api) -> None:  # type: ignore[no-untyped-def]
    client, _ = api
    fake = FakeEmbedder({"tokenisation": axis(0)})
    model.set_query_embedder(fake)
    client.get("/api/v1/search", params={"q": "  tokenisation  "})
    assert fake.queries == ["tokenisation"]  # embed_query, never embed_documents (the real one adds the prefix)


def test_the_ui_search_also_finds_what_only_the_vector_half_finds(api) -> None:  # type: ignore[no-untyped-def]
    client, _ = api
    model.set_query_embedder(FakeEmbedder({"tokenisation": axis(0)}))
    with_vectors = client.get("/", params={"q": "tokenisation"})
    assert with_vectors.status_code == 200 and "Stored credentials framework" in with_vectors.text
    model.set_query_embedder(None)  # fallback: the page is unchanged and keyword-only
    keyword_only = client.get("/", params={"q": "tokenisation"})
    assert keyword_only.status_code == 200 and "Stored credentials framework" not in keyword_only.text
    assert "Tokenisation rules for cards" in keyword_only.text


# --------------------------------------------------------------------------- Phase 4 edges (§6.1, §6.4)
def test_a_company_filing_responds_to_a_regulator_document_that_addresses_the_filer(clean_db: Engine) -> None:
    from regthreads.db.models import Company
    from regthreads.db.repo import companies as companies_repo

    with Session(bind=clean_db) as s:
        company = Company(key="example", name="Example Payments", aliases=[], regulated_as=["PA"], enabled=True)
        s.add(company)
        s.flush()
        rbi = make_source(s)
        bse = make_source(s, "bse_announcements", issuer="BSE", source_type=SourceType.EXCHANGE)
        addressed = ev(s, rbi, "ADDRESSED doc", 0, applies_to=["PA"])
        elsewhere = ev(s, rbi, "ELSEWHERE doc", 0, applies_to=["NO_SUCH_TYPE"])
        filing = ev(s, bse, "FILING doc", 10, doc_kind=DocKind.EXCHANGE_FILING)
        companies_repo.link_event_company(s, filing.id, company.id, "filer", 1.0, "listing")
        embedded(s, {"ADDRESSED": axis(0), "ELSEWHERE": at_cosine(0, 3, 0.8), "FILING": at_cosine(0, 1, 0.8)})
        similarity.run(s)
        got = {(link.src_event_id, link.dst_event_id): (link.link_type.value, link.confidence) for link in s.execute(select(EventLink)).scalars()}
        assert got[(filing.id, addressed.id)] == ("company_response", pytest.approx(0.55))
        assert (filing.id, elsewhere.id) not in got  # close in meaning, but not a document that addresses the filer


def test_an_npci_document_that_mentions_rbi_implements_an_earlier_rbi_document(clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        rbi = make_source(s)
        npci = make_source(s, "npci_upi", issuer="NPCI")
        direction = ev(s, rbi, "DIRECTION doc", 0)
        circular = ev(s, npci, "CIRCULAR doc", 20, extraction_meta={"llm": {"mentions_issuers": ["RBI"]}})
        silent = ev(s, npci, "SILENT doc", 20)  # same closeness, no mention of RBI
        embedded(s, {"DIRECTION": axis(0), "CIRCULAR": at_cosine(0, 1, 0.8), "SILENT": at_cosine(0, 2, 0.8)})
        similarity.run(s)
        got = {(link.src_event_id, link.dst_event_id): (link.link_type.value, link.confidence) for link in s.execute(select(EventLink)).scalars()}
        assert got[(circular.id, direction.id)] == ("implements", pytest.approx(0.60))
        assert got.get((silent.id, direction.id), ("none",))[0] != "implements"  # at most a weak "similar" edge
