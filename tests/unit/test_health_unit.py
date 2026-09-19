"""`/health` failure path, without a database (§13.4-9)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

from regthreads.api import app as app_module


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(app_module.create_app(), raise_server_exceptions=False) as c:
        yield c


def test_health_returns_503_when_the_database_is_unreachable(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    @contextmanager
    def boom() -> Iterator[None]:
        raise OSError("connection refused")
        yield  # pragma: no cover

    monkeypatch.setattr(app_module, "session", boom)
    response = client.get("/health")
    assert response.status_code == 503
    body = response.json()
    assert body["db"] == "unreachable"
    assert body["last_pipeline_tick"] is None


def test_health_does_not_leak_the_connection_string(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§10: DATABASE_URL carries a password and must never reach a response body."""

    @contextmanager
    def boom() -> Iterator[None]:
        raise OSError("could not connect to postgresql://regthreads:hunter2@db:5432/regthreads")
        yield  # pragma: no cover

    monkeypatch.setattr(app_module, "session", boom)
    assert "hunter2" not in client.get("/health").text
