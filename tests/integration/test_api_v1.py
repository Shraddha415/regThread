"""`/api/v1` (§7): events, detail, text, search; cursor pagination, filters, error envelope."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from regthreads.api.app import create_app
from regthreads.db.models import (
    ChangeType,
    Company,
    DocKind,
    EffectiveDateKind,
    EventCompany,
    EventLink,
    ExtractionStatus,
    LinkOrigin,
    LinkType,
    Thread,
    Vertical,
)
from regthreads.db.repo import sources as sources_repo
from regthreads.ist import IST
from tests.integration.factories import make_event, make_raw

pytestmark = pytest.mark.integration

T0 = dt.datetime(2026, 9, 20, 6, 0, tzinfo=dt.UTC)


class World:
    def __init__(self, client: TestClient, ids: dict[str, uuid.UUID]) -> None:
        self.client, self.ids = client, ids

    def get(self, path: str, **params: Any) -> Any:
        return self.client.get(path, params=params)


@pytest.fixture
def world(synced_db: Engine) -> Iterator[World]:
    ids: dict[str, uuid.UUID] = {}
    with Session(bind=synced_db) as s:
        rbi = sources_repo.get_by_key(s, "rbi_notifications")
        sebi = sources_repo.get_by_key(s, "sebi_rss")
        editorial = sources_repo.get_by_key(s, "editorial_medianama")
        assert rbi and sebi and editorial

        raw = make_raw(s, rbi, "The full text of the UPI circular.")
        upi = make_event(
            s, rbi, title="UPI payment aggregator guidelines", raw=raw, published_at=T0 + dt.timedelta(days=0),
            reference_number="RBI/2026-27/10", reference_aliases=["RBI/2026-27/10"], applies_to=["SCB"],
            verticals=[Vertical.PAYMENTS], relevance_score=0.9, change_type=ChangeType.NEW,
            effective_date=dt.date(2026, 11, 1), effective_date_kind=EffectiveDateKind.EXPLICIT,
            effective_date_confidence=0.9, summary="Payment aggregators must comply.",
            status=ExtractionStatus.RULES_DONE, key_changes=["a", "b"],
        )  # fmt: skip
        lend = make_event(
            s, rbi, title="Digital lending key facts statement", published_at=T0 + dt.timedelta(days=1),
            reference_number="RBI/2026-27/11", applies_to=["NBFC"], applies_to_exclusions=["NBFC_MFI"],
            verticals=[Vertical.LENDING], relevance_score=0.6, change_type=ChangeType.AMENDMENT,
            needs_review=True, review_reason="effective_date_unknown",
        )  # fmt: skip
        press = make_event(
            s, rbi, title="Treasury bill auction result", published_at=T0 + dt.timedelta(days=2), doc_kind=DocKind.PRESS_RELEASE,
            reference_number="RBI-PR/2026-27/1", verticals=[Vertical.OTHER], relevance_score=0.0,
        )  # fmt: skip
        order = make_event(
            s, sebi, title="Settlement order in the matter of a broker", published_at=T0 + dt.timedelta(days=3),
            doc_kind=DocKind.ORDER, verticals=[Vertical.OTHER],
        )  # fmt: skip
        ids.update(upi=upi.id, lend=lend.id, press=press.id, order=order.id)
        # an excerpt-retention source's event: no stored text, so no raw_text_url
        blog = make_event(
            s, editorial, title="Blog on UPI rules", published_at=T0 + dt.timedelta(days=4), doc_kind=DocKind.ARTICLE,
            verticals=[Vertical.PAYMENTS], relevance_score=0.5, excerpt="Short excerpt.", reference_number=None,
        )  # fmt: skip
        ids["blog"] = blog.id

        thread = Thread(title="UPI thread", root_event_id=upi.id, member_count=2)
        s.add(thread)
        s.flush()
        upi.thread_id = lend.thread_id = thread.id
        ids["thread"] = thread.id
        s.add(EventLink(src_event_id=lend.id, dst_event_id=upi.id, link_type=LinkType.AMENDS, confidence=0.95,
                        origin=LinkOrigin.RULE, evidence={"ref": "RBI/2026-27/10"}))  # fmt: skip
        company = Company(key="acme", name="Acme Pay", aliases=[], vertical=Vertical.PAYMENTS, regulated_as=[])
        s.add(company)
        s.flush()
        s.add(EventCompany(event_id=upi.id, company_id=company.id, relation="mentioned", confidence=0.9))
        s.commit()
    yield World(TestClient(create_app()), ids)


def titles(body: dict[str, Any]) -> list[str]:
    return [i["title"] for i in body["items"]]


# --------------------------------------------------------------------------- list
def test_events_are_newest_first_with_the_summary_fields(world: World) -> None:
    r = world.get("/api/v1/events")
    assert r.status_code == 200
    body = r.json()
    assert titles(body)[0] == "Blog on UPI rules" and body["next_cursor"] is None
    summary = next(i for i in body["items"] if i["title"].startswith("UPI payment"))
    assert set(summary) == {
        "id", "issuer", "source_type", "doc_kind", "title", "url", "pdf_url", "published_at", "effective_date",
        "effective_date_kind", "effective_date_confidence", "change_type", "applies_to", "verticals",
        "relevance_score", "summary", "thread_id", "reference_number", "needs_review",
    }  # fmt: skip
    assert summary["issuer"] == "RBI" and summary["source_type"] == "regulator" and summary["doc_kind"] == "circular"
    assert summary["verticals"] == ["payments"] and summary["effective_date"] == "2026-11-01"
    assert summary["reference_number"] == "RBI/2026-27/10" and summary["thread_id"] == str(world.ids["thread"])
    assert summary["published_at"].startswith("2026-09-20T06:00:00")


def test_cursor_pagination_walks_every_event_once_even_with_equal_timestamps(world: World, synced_db: Engine) -> None:
    with Session(bind=synced_db) as s:
        rbi = sources_repo.get_by_key(s, "rbi_notifications")
        for n in range(4):  # four events share one timestamp: only the id breaks the tie
            make_event(s, rbi, title=f"tie {n}", published_at=T0 + dt.timedelta(days=10))  # type: ignore[arg-type]
        s.commit()
    seen: list[str] = []
    cursor = None
    pages = 0
    while True:
        params: dict[str, Any] = {"page_size": 2}
        if cursor:
            params["cursor"] = cursor
        body = world.get("/api/v1/events", **params).json()
        seen += [i["id"] for i in body["items"]]
        pages += 1
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert len(seen) == len(set(seen)) == 9 and pages == 5
    # the order is (published_at DESC, id DESC)
    everything = world.get("/api/v1/events", page_size=200).json()["items"]
    assert [i["id"] for i in everything] == seen


def test_page_size_bounds_and_a_bad_cursor_are_400s_in_the_error_envelope(world: World) -> None:
    for params in ({"page_size": 0}, {"page_size": 201}):
        r = world.get("/api/v1/events", **params)
        assert r.status_code == 400
        assert r.json()["error"]["code"] == "invalid_parameter" and r.json()["error"]["details"]["errors"]
    r = world.get("/api/v1/events", cursor="not-a-cursor")
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_cursor"
    assert set(r.json()["error"]) == {"code", "message", "details"}


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"issuer": "SEBI"}, ["Settlement order in the matter of a broker"]),
        ({"issuer": ["SEBI", "RBI"], "doc_kind": "order"}, ["Settlement order in the matter of a broker"]),
        ({"source_type": "editorial"}, ["Blog on UPI rules"]),
        ({"vertical": "lending"}, ["Digital lending key facts statement"]),
        ({"vertical": ["lending", "payments"]}, ["Blog on UPI rules", "Digital lending key facts statement", "UPI payment aggregator guidelines"]),
        ({"change_type": "amendment"}, ["Digital lending key facts statement"]),
        ({"doc_kind": "press_release"}, ["Treasury bill auction result"]),
        ({"min_relevance": 0.8}, ["UPI payment aggregator guidelines"]),
        ({"needs_review": "true"}, ["Digital lending key facts statement"]),
        ({"effective_from": "2026-10-01", "effective_to": "2026-12-31"}, ["UPI payment aggregator guidelines"]),
        ({"q": "auction"}, ["Treasury bill auction result"]),
        ({"q": "RBI/2026-27/11"}, ["Digital lending key facts statement"]),  # reference numbers are searchable
    ],
)
def test_filters(world: World, params: dict[str, Any], expected: list[str]) -> None:
    assert titles(world.get("/api/v1/events", **params).json()) == expected


def test_thread_filter(world: World) -> None:
    body = world.get("/api/v1/events", thread_id=str(world.ids["thread"])).json()
    assert titles(body) == ["Digital lending key facts statement", "UPI payment aggregator guidelines"]


def test_applies_to_expands_parents_and_honours_exclusions(world: World) -> None:
    """§4.7: SCB covers PAYMENTS_BANK; an event excluding a child does not match that child."""
    assert titles(world.get("/api/v1/events", applies_to="PAYMENTS_BANK").json()) == ["UPI payment aggregator guidelines"]
    assert titles(world.get("/api/v1/events", applies_to="NBFC").json()) == ["Digital lending key facts statement"]
    assert titles(world.get("/api/v1/events", applies_to="NBFC_MFI").json()) == []  # carved out, and not a child match
    both = titles(world.get("/api/v1/events", applies_to=["NBFC", "SCB"]).json())
    assert set(both) == {"UPI payment aggregator guidelines", "Digital lending key facts statement"}


def test_since_and_until_are_ist_calendar_days(world: World, synced_db: Engine) -> None:
    """F053: 23:45 IST on the 15th and 00:30 IST on the 16th are 18:15 and 19:00 UTC on the *same* UTC day."""
    late = dt.datetime(2026, 10, 15, 23, 45, tzinfo=IST)
    early = dt.datetime(2026, 10, 16, 0, 30, tzinfo=IST)
    with Session(bind=synced_db) as s:
        rbi = sources_repo.get_by_key(s, "rbi_notifications")
        make_event(s, rbi, title="late on the 23rd", published_at=late.astimezone(dt.UTC))  # type: ignore[arg-type]
        make_event(s, rbi, title="early on the 24th", published_at=early.astimezone(dt.UTC))  # type: ignore[arg-type]
        s.commit()
    on_23 = titles(world.get("/api/v1/events", since="2026-10-15", until="2026-10-15").json())
    on_24 = titles(world.get("/api/v1/events", since="2026-10-16", until="2026-10-16").json())
    assert on_23 == ["late on the 23rd"] and on_24 == ["early on the 24th"]


@pytest.mark.parametrize(
    "params",
    [
        {"vertical": "crypto"},
        {"source_type": "alien"},
        {"change_type": "explosion"},
        {"doc_kind": "sonnet"},
        {"applies_to": "NOT_A_CODE"},
        {"since": "yesterday"},
        {"thread_id": "nope"},
        {"min_relevance": 2},
    ],
)
def test_an_invalid_filter_value_is_a_400(world: World, params: dict[str, Any]) -> None:
    r = world.get("/api/v1/events", **params)
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_parameter"


# --------------------------------------------------------------------------- detail
def test_event_detail(world: World) -> None:
    d = world.get(f"/api/v1/events/{world.ids['upi']}").json()
    assert d["title"] == "UPI payment aggregator guidelines" and d["key_changes"] == ["a", "b"]
    assert d["references_out"] == [] and d["reference_aliases"] == ["RBI/2026-27/10"]
    assert d["raw_text_url"] == f"/api/v1/events/{world.ids['upi']}/text"
    assert d["thread"] == {"id": str(world.ids["thread"]), "title": "UPI thread", "current_effective_date": None, "member_count": 2}
    assert d["companies"] == [{"key": "acme", "name": "Acme Pay", "relation": "mentioned", "confidence": pytest.approx(0.9)}]
    (link,) = d["links"]
    assert (link["direction"], link["link_type"], link["origin"]) == ("in", "amends", "rule")
    assert link["other"]["title"] == "Digital lending key facts statement"
    for key in ("applies_to_exclusions", "applies_to_raw", "effective_dates", "extraction_meta", "excerpt"):
        assert key in d


def test_the_other_end_of_a_link_sees_it_as_outbound(world: World) -> None:
    d = world.get(f"/api/v1/events/{world.ids['lend']}").json()
    assert [(link["direction"], link["link_type"]) for link in d["links"]] == [("out", "amends")]
    assert d["raw_text_url"] is None  # no raw document


def test_an_excerpt_source_has_no_raw_text_url(world: World) -> None:
    d = world.get(f"/api/v1/events/{world.ids['blog']}").json()
    assert d["raw_text_url"] is None and d["excerpt"] == "Short excerpt."


@pytest.mark.parametrize("ident", [str(uuid.uuid4()), "not-a-uuid"])
def test_unknown_events_are_404_in_the_envelope(world: World, ident: str) -> None:
    for path in (f"/api/v1/events/{ident}", f"/api/v1/events/{ident}/text"):
        r = world.get(path)
        assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"


# --------------------------------------------------------------------------- text
def test_text_is_plain_text_for_full_retention_only(world: World) -> None:
    r = world.get(f"/api/v1/events/{world.ids['upi']}/text")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
    assert r.text == "The full text of the UPI circular."
    assert world.get(f"/api/v1/events/{world.ids['blog']}/text").status_code == 404  # excerpt source
    assert world.get(f"/api/v1/events/{world.ids['press']}/text").status_code == 404  # no raw document


# --------------------------------------------------------------------------- search
def test_search_is_full_text_ranked_with_rrf_scores(world: World) -> None:
    body = world.get("/api/v1/search", q="UPI").json()
    hits = body["items"]
    assert {h["event"]["title"] for h in hits} == {"UPI payment aggregator guidelines", "Blog on UPI rules"}
    assert [h["matched"] for h in hits] == ["fts", "fts"]
    assert hits[0]["score"] == pytest.approx(1 / 61) and hits[1]["score"] == pytest.approx(1 / 62)


def test_search_supports_websearch_syntax_and_filters(world: World) -> None:
    assert [h["event"]["title"] for h in world.get("/api/v1/search", q="UPI -blog").json()["items"]] == [
        "UPI payment aggregator guidelines"
    ]
    assert [h["event"]["issuer"] for h in world.get("/api/v1/search", q="order broker", issuer="SEBI").json()["items"]] == ["SEBI"]
    assert world.get("/api/v1/search", q="UPI", vertical="lending").json()["items"] == []
    assert len(world.get("/api/v1/search", q="UPI", limit=1).json()["items"]) == 1
    assert world.get("/api/v1/search", q="UPI", since="2030-01-01").json()["items"] == []


@pytest.mark.parametrize("params", [{}, {"q": ""}, {"q": "   "}])
def test_an_empty_query_is_a_400(world: World, params: dict[str, Any]) -> None:
    r = world.get("/api/v1/search", **params)
    assert r.status_code == 400 and r.json()["error"]["code"] == "empty_query"


def test_search_limit_is_capped(world: World) -> None:
    assert world.get("/api/v1/search", q="UPI", limit=101).status_code == 400


def test_the_ui_error_pages_still_render_for_a_missing_page(world: World) -> None:
    """The /api error envelope must not have replaced the HTML error pages."""
    r = world.client.get("/events/not-a-real-id")
    assert r.status_code == 404 and "text/html" in r.headers["content-type"]
