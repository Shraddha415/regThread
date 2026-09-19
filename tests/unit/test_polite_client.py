"""`PoliteClient` (§4.2). §12 Phase 0 names the four behaviours tested here: spacing, ETag, robots,
breaker. No network: every request goes through `httpx.MockTransport`, and both the clock and `sleep`
are injected so spacing is asserted rather than waited for (§13.4-9).
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable

import httpx
import pytest

from regthreads.fetch.http import (
    BREAKER_THRESHOLD,
    CircuitOpen,
    FetchError,
    HostNotAllowed,
    PoliteClient,
    ResponseTooLarge,
    RobotsDisallowed,
)

EMAIL = "ops@regthreads.test"


class FakeClock:
    """A monotonic clock that only moves when something sleeps, so spacing is exactly measurable."""

    def __init__(self) -> None:
        self.t = 1000.0
        self.slept: list[float] = []

    def monotonic(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.t += seconds

    @property
    def total_slept(self) -> float:
        return sum(self.slept)


def make_client(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    clock: FakeClock | None = None,
    **kwargs: object,
) -> tuple[PoliteClient, FakeClock]:
    clock = clock or FakeClock()
    kwargs.setdefault("obey_robots", False)
    client = PoliteClient(
        contact_email=EMAIL,
        transport=httpx.MockTransport(handler),
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        **kwargs,  # type: ignore[arg-type]
    )
    return client, clock


def ok(body: bytes = b"hello", **headers: str) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=body, headers=headers)

    return handler


# =========================================================================== User-Agent (§4.2, NFR-4)
def test_user_agent_carries_the_contact_address() -> None:
    client, _ = make_client(ok())
    assert EMAIL in client.user_agent
    assert client.user_agent.startswith("regthreads/")


def test_user_agent_omits_the_url_when_repo_url_is_unset() -> None:
    """§4.2 writes a github.com/<owner> URL, but no setting supplies the owner (finding F29)."""
    client, _ = make_client(ok())
    assert "+" not in client.user_agent
    assert client.user_agent == f"regthreads/0.1.0 (contact: {EMAIL})"


def test_user_agent_includes_the_url_when_set() -> None:
    client, _ = make_client(ok(), repo_url="https://github.com/o/regthreads")
    assert "+https://github.com/o/regthreads; " in client.user_agent


def test_a_client_without_a_contact_address_is_refused() -> None:
    """NFR-4: a request with no way to reach us is the thing politeness is meant to prevent."""
    with pytest.raises(ValueError, match="contact address"):
        PoliteClient(contact_email="")


def test_the_user_agent_is_actually_sent() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["user-agent"])
        return httpx.Response(200, content=b"x")

    client, _ = make_client(handler)
    client.get("https://example.invalid/a")
    assert EMAIL in seen[0]


# =========================================================================== spacing (§4.2, NFR-4)
def test_two_requests_to_one_host_are_spaced() -> None:
    client, clock = make_client(ok())
    client.get("https://rbi.invalid/a")
    client.get("https://rbi.invalid/b")
    assert clock.total_slept == pytest.approx(5.0)


def test_requests_to_different_hosts_are_not_spaced() -> None:
    client, clock = make_client(ok())
    client.get("https://rbi.invalid/a")
    client.get("https://sebi.invalid/a")
    assert clock.slept == []


def test_sources_sharing_a_host_share_the_spacing() -> None:
    """Seven NPCI sources share one hostname; spacing is per host, not per source (finding F07)."""
    client, clock = make_client(ok())
    client.get("https://npci.invalid/upi", source_key="npci_upi")
    client.get("https://npci.invalid/rupay", source_key="npci_rupay")
    assert clock.total_slept == pytest.approx(5.0)


def test_reddit_gets_its_two_second_interval() -> None:
    client, clock = make_client(ok())
    client.get("https://www.reddit.com/r/a/.rss")
    client.get("https://www.reddit.com/r/b/.rss")
    assert clock.total_slept == pytest.approx(2.0)


def test_a_host_interval_below_the_floor_is_raised_to_it() -> None:
    """NFR-4 says 5 s, §4.2 carves out 2 s for Reddit; nothing may go below that."""
    client, _ = make_client(ok(), host_intervals={"fast.invalid": 0.1})
    assert client.interval_for("fast.invalid") == 2.0


def test_no_sleep_before_the_first_request_to_a_host() -> None:
    client, clock = make_client(ok())
    client.get("https://rbi.invalid/a")
    assert clock.slept == []


def test_time_already_elapsed_counts_towards_the_interval() -> None:
    client, clock = make_client(ok())
    client.get("https://rbi.invalid/a")
    clock.t += 4.0
    client.get("https://rbi.invalid/b")
    assert clock.total_slept == pytest.approx(1.0)


# =========================================================================== conditional GET (§4.2, F06)
def test_an_etag_is_sent_as_if_none_match() -> None:
    seen: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(dict(request.headers))
        return httpx.Response(304)

    client, _ = make_client(handler)
    client.get("https://rbi.invalid/feed.xml", etag='W/"abc"')
    assert seen[0]["if-none-match"] == 'W/"abc"'


def test_a_last_modified_is_sent_as_if_modified_since() -> None:
    seen: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(dict(request.headers))
        return httpx.Response(304)

    client, _ = make_client(handler)
    client.get("https://rbi.invalid/feed.xml", last_modified="Wed, 21 Oct 2026 07:28:00 GMT")
    assert seen[0]["if-modified-since"] == "Wed, 21 Oct 2026 07:28:00 GMT"


def test_no_validator_is_sent_when_none_is_given() -> None:
    """Finding F06: a document download must not inherit the listing's ETag and 304 silently."""
    seen: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(dict(request.headers))
        return httpx.Response(200, content=b"pdf")

    client, _ = make_client(handler)
    client.get("https://rbi.invalid/circular.pdf")
    assert "if-none-match" not in seen[0]
    assert "if-modified-since" not in seen[0]


def test_a_304_is_reported_as_not_modified_with_no_body() -> None:
    client, _ = make_client(lambda r: httpx.Response(304))
    response = client.get("https://rbi.invalid/feed.xml", etag='"x"')
    assert response.not_modified
    assert response.content == b""
    assert response.status_code == 304


def test_response_validators_are_exposed_for_the_next_run() -> None:
    client, _ = make_client(ok(b"<rss/>", etag='"v2"', **{"last-modified": "Wed, 21 Oct 2026 07:28:00 GMT"}))
    response = client.get("https://rbi.invalid/feed.xml")
    assert response.etag == '"v2"'
    assert response.last_modified == "Wed, 21 Oct 2026 07:28:00 GMT"
    assert not response.not_modified


def test_mime_is_parsed_without_the_charset() -> None:
    client, _ = make_client(ok(b"{}", **{"content-type": "application/json; charset=utf-8"}))
    assert client.get("https://x.invalid/a").mime == "application/json"


# =========================================================================== robots.txt (§4.2, NFR-4)
def robots_handler(body: str, *, page_status: int = 200) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=body)
        return httpx.Response(page_status, content=b"page")

    return handler


def test_a_disallowed_path_raises() -> None:
    client, _ = make_client(robots_handler("User-agent: *\nDisallow: /private/"), obey_robots=True)
    with pytest.raises(RobotsDisallowed):
        client.get("https://rbi.invalid/private/x")


def test_an_allowed_path_is_fetched() -> None:
    client, _ = make_client(robots_handler("User-agent: *\nDisallow: /private/"), obey_robots=True)
    assert client.get("https://rbi.invalid/public/x").status_code == 200


def test_robots_is_fetched_once_per_host() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /")
        return httpx.Response(200, content=b"page")

    client, _ = make_client(handler, obey_robots=True)
    client.get("https://rbi.invalid/a")
    client.get("https://rbi.invalid/b")
    assert calls.count("/robots.txt") == 1


def test_a_missing_robots_file_allows_everything() -> None:
    """404 means no restrictions — the standard crawler convention; §4.2 states no rule."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, content=b"page")

    client, _ = make_client(handler, obey_robots=True)
    assert client.get("https://rbi.invalid/a").status_code == 200


def test_an_unreachable_robots_file_allows_everything() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            raise httpx.ConnectError("no route to host")
        return httpx.Response(200, content=b"page")

    client, _ = make_client(handler, obey_robots=True)
    assert client.get("https://rbi.invalid/a").status_code == 200


def test_a_disallowed_url_makes_no_page_request() -> None:
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /")
        return httpx.Response(200, content=b"page")

    client, _ = make_client(handler, obey_robots=True)
    with pytest.raises(RobotsDisallowed):
        client.get("https://rbi.invalid/a")
    assert paths == ["/robots.txt"]


# =========================================================================== circuit breaker (§4.2)
def failing() -> Callable[[httpx.Request], httpx.Response]:
    return lambda r: httpx.Response(500)


def test_five_consecutive_failures_open_the_breaker() -> None:
    client, _ = make_client(failing(), max_attempts=1)
    for _ in range(BREAKER_THRESHOLD):
        with pytest.raises(FetchError):
            client.get("https://rbi.invalid/a", source_key="rbi_notifications")
    state = client.breaker_state("rbi_notifications")
    assert state.consecutive_failures == BREAKER_THRESHOLD
    assert state.degraded_until is not None


def test_an_open_breaker_refuses_without_making_a_request() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(500)

    client, _ = make_client(handler, max_attempts=1)
    for _ in range(BREAKER_THRESHOLD):
        with pytest.raises(FetchError):
            client.get("https://rbi.invalid/a", source_key="rbi")
    before = len(calls)
    with pytest.raises(CircuitOpen):
        client.get("https://rbi.invalid/a", source_key="rbi")
    assert len(calls) == before


def test_the_breaker_reopens_after_the_cooldown() -> None:
    """§4.2: degraded for six hours, then the source is tried again."""
    moment = dt.datetime(2026, 9, 19, 12, 0, tzinfo=dt.UTC)
    statuses = [500] * BREAKER_THRESHOLD + [200]

    def handler(request: httpx.Request) -> httpx.Response:
        code = statuses.pop(0)
        return httpx.Response(code, content=b"ok" if code == 200 else b"")

    client, _ = make_client(handler, max_attempts=1)
    client.now = lambda: moment  # type: ignore[method-assign]
    for _ in range(BREAKER_THRESHOLD):
        with pytest.raises(FetchError):
            client.get("https://rbi.invalid/a", source_key="rbi")

    client.now = lambda: moment + dt.timedelta(hours=6, minutes=1)  # type: ignore[method-assign]
    assert client.get("https://rbi.invalid/a", source_key="rbi").status_code == 200


def test_a_success_resets_the_failure_count() -> None:
    statuses = [500, 500, 200]

    def handler(request: httpx.Request) -> httpx.Response:
        code = statuses.pop(0)
        return httpx.Response(code, content=b"ok" if code == 200 else b"")

    client, _ = make_client(handler, max_attempts=1)
    for _ in range(2):
        with pytest.raises(FetchError):
            client.get("https://rbi.invalid/a", source_key="rbi")
    client.get("https://rbi.invalid/a", source_key="rbi")
    assert client.breaker_state("rbi").consecutive_failures == 0


def test_breakers_are_per_source_not_global() -> None:
    client, _ = make_client(failing(), max_attempts=1)
    for _ in range(BREAKER_THRESHOLD):
        with pytest.raises(FetchError):
            client.get("https://rbi.invalid/a", source_key="rbi")
    assert client.breaker_state("sebi").consecutive_failures == 0
    assert not client.breaker_state("sebi").is_open(dt.datetime.now(dt.UTC))


def test_a_call_without_a_source_key_never_trips_a_breaker() -> None:
    """`sources probe` must report a failure, not become degraded because of one."""
    client, _ = make_client(failing(), max_attempts=1)
    for _ in range(BREAKER_THRESHOLD + 2):
        with pytest.raises(FetchError):
            client.get("https://rbi.invalid/a")
    assert client._breakers == {}


def test_a_persisted_degraded_until_can_be_restored() -> None:
    """The driver owns persistence (finding F08); the client only holds the state."""
    client, _ = make_client(ok())
    until = dt.datetime.now(dt.UTC) + dt.timedelta(hours=1)
    client.load_breaker("rbi", until)
    with pytest.raises(CircuitOpen):
        client.get("https://rbi.invalid/a", source_key="rbi")


# =========================================================================== retries (§4.2)
@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_retryable_statuses_are_retried_then_succeed(status: int) -> None:
    statuses = [status, 200]

    def handler(request: httpx.Request) -> httpx.Response:
        code = statuses.pop(0)
        return httpx.Response(code, content=b"ok" if code == 200 else b"")

    client, _ = make_client(handler)
    assert client.get("https://rbi.invalid/a").status_code == 200


@pytest.mark.parametrize("status", [400, 401, 403, 404, 410])
def test_client_errors_are_not_retried(status: int) -> None:
    """§4.2: never retry a 4xx other than 429 — the answer will not change."""
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(status)

    client, _ = make_client(handler)
    with pytest.raises(FetchError):
        client.get("https://rbi.invalid/a")
    assert len(calls) == 1


def test_retries_give_up_after_three_attempts() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(503)

    client, _ = make_client(handler)
    with pytest.raises(FetchError):
        client.get("https://rbi.invalid/a")
    assert len(calls) == 3


def test_a_transport_error_is_retried() -> None:
    attempts = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise httpx.ConnectError("boom")
        return httpx.Response(200, content=b"ok")

    client, _ = make_client(handler)
    assert client.get("https://rbi.invalid/a").content == b"ok"
    assert attempts["n"] == 3


def test_backoff_is_bounded() -> None:
    """§4.2: exponential, capped at 30 s. A run that blocks for minutes is worse than a failed run.

    `clock.slept` interleaves two kinds of wait — tenacity's backoff and PoliteClient's per-host
    spacing, the latter topped up by however much the backoff already consumed — so the assertion is on
    the bound that matters rather than on each individual value.
    """
    client, clock = make_client(lambda r: httpx.Response(503))
    with pytest.raises(FetchError):
        client.get("https://rbi.invalid/a")
    assert clock.slept, "three failing attempts should have waited between them"
    assert max(clock.slept) <= 30.0
    assert clock.total_slept <= 70.0


def test_backoff_grows_between_attempts() -> None:
    """Fixed-interval retries against a rate limiter are what earn a longer ban."""
    client, clock = make_client(lambda r: httpx.Response(429))
    with pytest.raises(FetchError):
        client.get("https://rbi.invalid/a")
    backoffs = [s for s in clock.slept if s >= 2.0]
    assert len(backoffs) >= 2
    assert backoffs[-1] > backoffs[0]


# =========================================================================== size cap (§4.2, §10)
def test_an_oversized_content_length_is_refused_before_reading() -> None:
    client, _ = make_client(
        ok(b"x", **{"content-length": str(26 * 1024 * 1024)}), max_bytes=25 * 1024 * 1024
    )
    with pytest.raises(ResponseTooLarge):
        client.get("https://rbi.invalid/huge.pdf")


def test_a_body_over_the_cap_is_refused_even_without_content_length() -> None:
    """A server that understates its length must not be able to make us buffer without limit."""
    client, _ = make_client(ok(b"y" * 5000), max_bytes=1000)
    with pytest.raises(ResponseTooLarge):
        client.get("https://rbi.invalid/huge.pdf")


def test_a_body_under_the_cap_is_returned_whole() -> None:
    client, _ = make_client(ok(b"z" * 900), max_bytes=1000)
    assert len(client.get("https://rbi.invalid/ok.pdf").content) == 900


# =========================================================================== SSRF hygiene (§10)
def test_a_host_outside_the_allow_list_is_refused() -> None:
    client, _ = make_client(ok())
    with pytest.raises(HostNotAllowed):
        client.get("https://evil.invalid/a", allowed_hosts={"rbi.invalid"})


def test_an_allowed_host_passes() -> None:
    client, _ = make_client(ok())
    assert client.get("https://rbi.invalid/a", allowed_hosts={"rbi.invalid"}).status_code == 200


def test_a_redirect_off_the_allow_list_is_refused() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "rbi.invalid":
            return httpx.Response(302, headers={"location": "https://evil.invalid/x"})
        return httpx.Response(200, content=b"pwned")

    client, _ = make_client(handler)
    with pytest.raises(HostNotAllowed):
        client.get("https://rbi.invalid/a", allowed_hosts={"rbi.invalid"})


def test_no_allow_list_means_no_restriction() -> None:
    client, _ = make_client(ok())
    assert client.get("https://anything.invalid/a").status_code == 200


# =========================================================================== misc
def test_redirects_are_followed_and_the_final_url_reported() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/old":
            return httpx.Response(301, headers={"location": "https://rbi.invalid/new"})
        return httpx.Response(200, content=b"moved")

    client, _ = make_client(handler)
    response = client.get("https://rbi.invalid/old")
    assert response.final_url == "https://rbi.invalid/new"
    assert response.url == "https://rbi.invalid/old"


def test_the_client_closes_cleanly_as_a_context_manager() -> None:
    with PoliteClient(contact_email=EMAIL, transport=httpx.MockTransport(ok()), obey_robots=False) as c:
        assert c.get("https://x.invalid/a").status_code == 200
