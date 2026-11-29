"""The UI pages against the real database (§7).

Each test owns one source and two events it creates, and removes them afterwards, so it does not care
what else is in the database.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete
from sqlalchemy.orm import Session

from regthreads.api.app import create_app
from regthreads.db.models import (
    ChangeType,
    DocKind,
    EffectiveDateKind,
    EntityType,
    Event,
    FetchKind,
    Source,
    SourceType,
    Vertical,
)
from regthreads.ist import to_ist_date

pytestmark = pytest.mark.integration

KEY = "test_pages_source"
TITLE = "Zebra-crossing test circular on escrow widgets"


@pytest.fixture
def docs(db_engine: Engine) -> Iterator[dict[str, uuid.UUID]]:
    ids = {"due": uuid.uuid4(), "other": uuid.uuid4()}
    with Session(db_engine) as s:
        s.execute(delete(Event).where(Event.dedup_key.like("test:pages:%")))
        s.execute(delete(Source).where(Source.key == KEY))
        s.merge(EntityType(code="PSO", label="Payment System Operators", regulator="RBI"))
        s.merge(EntityType(code="PA", label="Payment Aggregators", regulator="RBI", parent_code="PSO"))
        s.merge(EntityType(code="NBFC", label="Non-Banking Financial Companies", regulator="RBI"))
        source = Source(
            key=KEY,
            name="Test source",
            source_type=SourceType.REGULATOR,
            issuer="RBI",
            fetch_kind=FetchKind.RSS,
            url="https://example.invalid/feed",
            cadence_minutes=30,
            expected_max_gap_hours=72,
        )
        s.add(source)
        s.flush()
        common = {
            "source_id": source.id,
            "source_type": SourceType.REGULATOR,
            "issuer": "RBI",
            "url": "https://example.invalid/doc",
            "published_at": dt.datetime.now(dt.UTC),
            "doc_kind": DocKind.CIRCULAR,
            "change_type": ChangeType.NEW,
            "content_hash": "x",
        }
        s.add(
            Event(
                id=ids["due"],
                title=TITLE,
                dedup_key="test:pages:due",
                reference_number="RBI/2099-00/7001",
                effective_date=to_ist_date(dt.datetime.now(dt.UTC)) + dt.timedelta(days=3),  # the page counts IST days
                effective_date_kind=EffectiveDateKind.EXPLICIT,
                applies_to=["PSO"],
                verticals=[Vertical.PAYMENTS],
                summary="Widgets must be reconciled.",
                **common,
            )
        )
        s.add(
            Event(
                id=ids["other"],
                title="Unrelated securities notice",
                dedup_key="test:pages:other",
                verticals=[Vertical.OTHER],
                **common,
            )
        )
        s.commit()
    yield ids
    with Session(db_engine) as s:
        s.execute(delete(Event).where(Event.dedup_key.like("test:pages:%")))
        s.execute(delete(Source).where(Source.key == KEY))
        s.commit()


@pytest.fixture
def client(db_engine: Engine) -> Iterator[TestClient]:
    with TestClient(create_app()) as c:
        yield c


def test_briefing_lists_the_document_and_its_deadline(client: TestClient, docs: dict[str, uuid.UUID]) -> None:
    page = client.get("/")
    assert page.status_code == 200
    assert TITLE in page.text
    assert "in 3 days" in page.text
    assert f'href="/events/{docs["due"]}"' in page.text


def test_other_vertical_is_hidden_by_default_and_shown_on_request(
    client: TestClient, docs: dict[str, uuid.UUID]
) -> None:
    """FR-4: `other` is stored and searchable but excluded from the default view."""
    assert "Unrelated securities notice" not in client.get("/").text
    assert "Unrelated securities notice" in client.get("/?vertical=other").text


def test_search_finds_by_reference_number(client: TestClient, docs: dict[str, uuid.UUID]) -> None:
    assert TITLE in client.get("/?q=RBI/2099-00/7001").text
    assert TITLE not in client.get("/?q=nothing-matches-this-zzz").text


def test_reader_profile_marks_and_filters(client: TestClient, docs: dict[str, uuid.UUID]) -> None:
    """§4.7: a document addressed to PSO binds a payment aggregator, and not an NBFC."""
    client.cookies.set("rt_as", "PA")
    assert "Applies to you" in client.get("/?q=zebra-crossing").text
    client.cookies.set("rt_as", "NBFC")
    assert "Does not apply to you" in client.get("/?q=zebra-crossing").text
    assert TITLE not in client.get("/?q=zebra-crossing&mine=1").text


def test_profile_post_sets_the_cookie_and_never_redirects_off_site(client: TestClient) -> None:
    response = client.post("/profile", data={"as": ["PA", "NBFC"], "next": "//evil.example/x"}, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    assert "rt_as=PA.NBFC;" in response.headers["set-cookie"]


def test_event_page_and_missing_pages(client: TestClient, docs: dict[str, uuid.UUID]) -> None:
    page = client.get(f"/events/{docs['due']}")
    assert page.status_code == 200
    assert "RBI/2099-00/7001" in page.text
    assert client.get(f"/events/{uuid.uuid4()}").status_code == 404
    assert client.get("/events/not-a-uuid").status_code == 404
    assert client.get(f"/threads/{uuid.uuid4()}").status_code == 404
    assert "Back to the briefing" in client.get("/no-such-page").text


def test_bad_cursor_is_a_400(client: TestClient) -> None:
    assert client.get("/?cursor=garbage").status_code == 400


def test_sources_page_lists_the_source(client: TestClient, docs: dict[str, uuid.UUID]) -> None:
    page = client.get("/sources")
    assert page.status_code == 200
    assert "Test source" in page.text
    assert "Waiting for first fetch" in page.text


def test_an_issuer_filter_lifts_the_default_area_restriction(client: TestClient, docs: dict[str, uuid.UUID]) -> None:
    """Asking for one issuer must not dead-end because its documents sit under `other`."""
    assert "Unrelated securities notice" in client.get("/?issuer=RBI").text


def test_a_percent_sign_is_searched_literally(client: TestClient, docs: dict[str, uuid.UUID]) -> None:
    assert TITLE not in client.get("/?q=%25").text


def test_search_finds_documents_by_who_they_address(client: TestClient, docs: dict[str, uuid.UUID]) -> None:
    """ "payment system operators" appears in no title or summary; it is who the circular is addressed to."""
    assert TITLE in client.get("/?q=payment+system+operators").text


def test_profile_can_be_cleared(client: TestClient) -> None:
    response = client.post("/profile", data={"as": ["PA"], "clear": "1", "next": "/sources"}, follow_redirects=False)
    assert response.headers["location"] == "/sources"
    assert "rt_as=;" in response.headers["set-cookie"] or 'rt_as="";' in response.headers["set-cookie"]


def test_error_pages_keep_the_navigation(client: TestClient, docs: dict[str, uuid.UUID]) -> None:
    page = client.get("/no-such-page")
    assert page.status_code == 404
    assert "There is nothing at this address." in page.text
    assert 'href="/sources"' in page.text


def test_timeline_dial_and_tour_are_on_the_briefing(client: TestClient, docs: dict[str, uuid.UUID]) -> None:
    page = client.get(f"/?pick={docs['due']}").text
    assert f'id="node-{docs["due"]}"' in page and 'aria-current="true"' in page
    assert "days left" in page and "See the full story" in page
    assert 'id="guide"' in page and "tour.js" in page


def test_a_bad_pick_falls_back_to_the_first_date(client: TestClient, docs: dict[str, uuid.UUID]) -> None:
    assert client.get("/?pick=not-an-id").status_code == 200
