"""`/health` against the real database (§7, Phase 0 Definition of Done)."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from regthreads.api.app import create_app
from regthreads.db.repo.pipeline_state import TICK_KEY

pytestmark = pytest.mark.integration


@pytest.fixture
def client(db_engine: Engine) -> Iterator[TestClient]:
    with TestClient(create_app()) as c:
        yield c


@pytest.fixture(autouse=True)
def no_tick_row(db_engine: Engine) -> Iterator[None]:
    """Each test owns `pipeline_state['pipeline.tick']` and leaves it absent."""
    with db_engine.begin() as conn:
        conn.execute(text("delete from pipeline_state where key = :k"), {"k": TICK_KEY})
    yield
    with db_engine.begin() as conn:
        conn.execute(text("delete from pipeline_state where key = :k"), {"k": TICK_KEY})


def _write_tick(engine: Engine, when: dt.datetime) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "insert into pipeline_state (key, value, updated_at) values (:k, '{}'::jsonb, :t) "
                "on conflict (key) do update set updated_at = excluded.updated_at"
            ),
            {"k": TICK_KEY, "t": when},
        )


def test_fresh_install_is_healthy_with_a_null_tick(client: TestClient) -> None:
    """The Phase 0 Definition of Done: `docker compose up` → /health 200, before any tick has run."""
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "db": "ok", "last_pipeline_tick": None}


def test_a_recent_tick_is_reported_and_healthy(client: TestClient, db_engine: Engine) -> None:
    when = dt.datetime.now(dt.UTC) - dt.timedelta(minutes=5)
    _write_tick(db_engine, when)
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["last_pipeline_tick"] is not None
    assert dt.datetime.fromisoformat(body["last_pipeline_tick"]) == when


def test_a_tick_older_than_sixty_minutes_is_unhealthy(client: TestClient, db_engine: Engine) -> None:
    _write_tick(db_engine, dt.datetime.now(dt.UTC) - dt.timedelta(minutes=61))
    response = client.get("/health")
    assert response.status_code == 503
    assert response.json()["status"] == "stale"


def test_timestamps_are_reported_in_utc(client: TestClient, db_engine: Engine) -> None:
    """§13.4-10: stored UTC. IST rendering is the UI's job, not the API's."""
    _write_tick(db_engine, dt.datetime.now(dt.UTC) - dt.timedelta(minutes=1))
    reported = dt.datetime.fromisoformat(client.get("/health").json()["last_pipeline_tick"])
    assert reported.utcoffset() == dt.timedelta(0)
