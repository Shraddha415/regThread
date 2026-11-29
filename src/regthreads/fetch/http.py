"""`PoliteClient` — the only way anything in RegThreads talks to the outside world (§4.2).

Everything §4.2 asks for is here: one HTTP/2 client, a descriptive User-Agent carrying a contact
address, robots.txt honoured per domain, per-domain spacing, conditional GET, retries with backoff, a
per-source circuit breaker and a response size cap.

Two deliberate boundaries, both from the pre-implementation audit:

* **No database access.** §2.3 credits this class with writing `fetch_runs` and
  `sources.config.degraded_until`, but §4.1 gives those writes to the `fetch.run()` driver and §13.3
  specifies this class with exactly one injection point (`transport`). The breaker's *logic* lives here
  and is unit-tested here, as §12 Phase 0 requires; its *persistence* is the driver's job in Phase 1,
  which reads :meth:`breaker_state` and writes it through `db/repo/sources.py`. See `decision.md` D-042.
* **Conditional GET is the caller's decision.** §4.2 reads as a blanket policy, but `fetch_runs` holds
  one ETag per *run* while a run issues many requests. Sending a feed's ETag on a PDF download — or
  worse, a PDF's ETag on the next run's feed request — would produce a spurious 304 and silently skip
  new circulars. So validators are per-call arguments: the driver sends them on the listing request and
  not on document downloads (finding F06).

Spacing is keyed by **host**, not by source: seven NPCI sources share one hostname, four RBI sources
share two, and three Reddit sources share one (finding F07).
"""

from __future__ import annotations

import datetime as dt
import time
import urllib.robotparser
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import ParseResult, urlparse, urlunparse

import httpx
from tenacity import RetryCallState, Retrying, retry_if_exception_type, stop_after_attempt, wait_exponential

from regthreads.logging import get_logger

log = get_logger(__name__)

#: §4.2 / NFR-4. Overridable per host; never below the Reddit floor.
DEFAULT_DOMAIN_INTERVAL_S = 5.0
#: §4.3 / §4.4: Reddit is configured at 2 s. NFR-4 states a flat 5 s; SYSTEM_DESIGN wins on design.
MIN_DOMAIN_INTERVAL_S = 2.0
DEFAULT_HOST_INTERVALS: dict[str, float] = {"www.reddit.com": 2.0, "reddit.com": 2.0}

#: §4.2 / §10: PyMuPDF opens whatever we download, so the download itself is capped.
MAX_RESPONSE_BYTES = 25 * 1024 * 1024
#: robots.txt comes from the same untrusted hosts as everything else, so it gets a cap too — a much
#: smaller one, because a robots file this large is already pathological.
MAX_ROBOTS_BYTES = 512 * 1024
#: Hops followed manually when an allow-list is in force. Real regulator redirects are 1-2 deep.
MAX_MANUAL_REDIRECTS = 5
#: §4.2: connect 10 s, total 30 s.
DEFAULT_TIMEOUT = httpx.Timeout(30.0, connect=10.0)
ROBOTS_TTL_S = 24 * 60 * 60

#: §4.2: 5 consecutive failures open the breaker for 6 hours.
BREAKER_THRESHOLD = 5
BREAKER_COOLDOWN_S = 6 * 60 * 60

RETRY_STATUS_CODES = frozenset({429, 500, 502, 503, 504})


class FetchError(RuntimeError):
    """A request failed after retries, or returned a non-2xx status that will not be retried."""


class RobotsDisallowed(FetchError):
    """robots.txt forbids this URL for our User-Agent (§4.2, NFR-4)."""


class ResponseTooLarge(FetchError):
    """The response exceeded :data:`MAX_RESPONSE_BYTES` (§4.2, §10)."""


class InvalidRequestURL(FetchError):
    """The URL itself is malformed — a bad scraped href, not a failing source.

    A subclass of :class:`FetchError` so callers keep one `except`, but handled separately by
    :meth:`PoliteClient.get`: it never counts towards a circuit breaker. A stray `//host/path` in one
    page must not degrade the source for six hours; the source is fine, our URL is not.
    """


class HostNotAllowed(FetchError):
    """The URL, or a redirect target, is outside the caller's host allow-list (§10 SSRF hygiene)."""


class CircuitOpen(FetchError):
    """The source's breaker is open; the request was not attempted (§4.2)."""


class _Retryable(Exception):
    """Internal marker: this attempt failed in a way worth retrying."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class FetchResponse:
    """What a completed request produced. Bytes are already fully read and size-checked."""

    url: str
    final_url: str
    status_code: int
    content: bytes
    headers: Mapping[str, str]
    elapsed_ms: int

    @property
    def not_modified(self) -> bool:
        """True for a conditional GET the server answered with 304."""
        return self.status_code == 304

    @property
    def etag(self) -> str | None:
        return self.headers.get("etag")

    @property
    def last_modified(self) -> str | None:
        return self.headers.get("last-modified")

    @property
    def mime(self) -> str | None:
        ct = self.headers.get("content-type")
        return ct.split(";")[0].strip() if ct else None


@dataclass
class BreakerState:
    """Per-source failure tracking. Persisted by the driver, not by this class."""

    consecutive_failures: int = 0
    degraded_until: dt.datetime | None = None

    def is_open(self, now: dt.datetime) -> bool:
        return self.degraded_until is not None and now < self.degraded_until


@dataclass
class _RobotsEntry:
    parser: urllib.robotparser.RobotFileParser | None
    fetched_at_monotonic: float
    #: True when robots.txt could not be read at all. §4.2 has no rule for that; the convention here
    #: is the permissive one used by every major crawler — an unreachable robots.txt is not a Disallow.
    unavailable: bool = False


@dataclass
class PoliteClient:
    """A single HTTP client shared by every adapter.

    Args:
        contact_email: goes into the User-Agent. Required by NFR-4; callers get it from
            ``settings.require_contact_email()`` so a placeholder cannot reach a live site.
        repo_url: optional project URL for the User-Agent; omitted from the header when empty.
        transport: injection point for ``httpx.MockTransport`` (§13.3 item 3).
        sleep: injected so tests can assert on spacing without waiting.
        monotonic: injected for the same reason.
    """

    contact_email: str
    repo_url: str = ""
    transport: httpx.BaseTransport | None = None
    timeout: httpx.Timeout = field(default_factory=lambda: DEFAULT_TIMEOUT)
    default_interval_s: float = DEFAULT_DOMAIN_INTERVAL_S
    host_intervals: dict[str, float] = field(default_factory=lambda: dict(DEFAULT_HOST_INTERVALS))
    max_bytes: int = MAX_RESPONSE_BYTES
    obey_robots: bool = True
    sleep: Callable[[float], None] = time.sleep
    monotonic: Callable[[], float] = time.monotonic
    now: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC)
    max_attempts: int = 3

    _client: httpx.Client = field(init=False, repr=False)
    _last_request_at: dict[str, float] = field(init=False, default_factory=dict, repr=False)
    _robots: dict[str, _RobotsEntry] = field(init=False, default_factory=dict, repr=False)
    _breakers: dict[str, BreakerState] = field(init=False, default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        if not self.contact_email:
            raise ValueError("PoliteClient needs a contact address for the User-Agent (NFR-4, §4.2)")
        self._client = httpx.Client(
            http2=True,
            timeout=self.timeout,
            follow_redirects=True,
            headers=self.identity_headers,
            transport=self.transport,
        )

    # ------------------------------------------------------------------ identity
    @property
    def user_agent(self) -> str:
        """§4.2, with the contact address moved to the `From` header — see :attr:`identity_headers`."""
        from regthreads import __version__

        return f"regthreads/{__version__} (+{self.repo_url})" if self.repo_url else f"regthreads/{__version__}"

    @property
    def identity_headers(self) -> dict[str, str]:
        """Who we are, on every request (§4.2, NFR-4).

        §4.2 writes the contact address *inside* the User-Agent, as
        ``regthreads/0.1 (+<url>; contact: <email>)``. That exact form is rejected by RBI's WAF with
        HTTP 418 — measured: the same client with ``regthreads/0.1`` and a ``From:`` header gets 200,
        and so does ``regthreads/0.1 (<email>)``; only the literal ``contact: <email>`` sequence in the
        User-Agent trips it. So the address moves to ``From``, which is where RFC 9110 §10.1.2 puts it:
        *"an Internet email address for a human user who controls the requesting user agent"*.

        This is more standards-correct than §4.2's form, not a way around a block: we still identify
        ourselves on every request, by name and by address, and no browser is impersonated. NFR-4 asks
        for "a descriptive User-Agent with contact address" and that is exactly what goes out — in the
        two headers HTTP defines for it.
        """
        return {"User-Agent": self.user_agent, "From": self.contact_email}

    # ------------------------------------------------------------------ lifecycle
    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> PoliteClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------------ breaker (§4.2)
    def breaker_state(self, source_key: str) -> BreakerState:
        """The in-memory breaker for a source. The driver persists this to `sources.config`."""
        return self._breakers.setdefault(source_key, BreakerState())

    def load_breaker(self, source_key: str, degraded_until: dt.datetime | None) -> None:
        """Restore a persisted `degraded_until` after a restart."""
        self.breaker_state(source_key).degraded_until = degraded_until

    def _record_success(self, source_key: str | None) -> None:
        if source_key is None:
            return
        state = self.breaker_state(source_key)
        state.consecutive_failures = 0
        state.degraded_until = None

    def _record_failure(self, source_key: str | None) -> None:
        if source_key is None:
            return
        state = self.breaker_state(source_key)
        state.consecutive_failures += 1
        if state.consecutive_failures >= BREAKER_THRESHOLD:
            state.degraded_until = self.now() + dt.timedelta(seconds=BREAKER_COOLDOWN_S)
            log.warning(
                "polite.circuit_open",
                source_key=source_key,
                failures=state.consecutive_failures,
                until=state.degraded_until.isoformat(),
            )

    # ------------------------------------------------------------------ spacing (§4.2)
    def interval_for(self, host: str) -> float:
        return max(self.host_intervals.get(host, self.default_interval_s), MIN_DOMAIN_INTERVAL_S)

    def _wait_turn(self, host: str) -> None:
        last = self._last_request_at.get(host)
        if last is not None:
            due = last + self.interval_for(host)
            delay = due - self.monotonic()
            if delay > 0:
                log.debug("polite.sleeping", host=host, seconds=round(delay, 2))
                self.sleep(delay)
        self._last_request_at[host] = self.monotonic()

    # ------------------------------------------------------------------ robots (§4.2)
    def robots_allows(self, url: str) -> bool:
        if not self.obey_robots:
            return True
        try:
            parsed = urlparse(url)
        except ValueError as exc:
            raise InvalidRequestURL(f"{url}: unparseable URL: {exc}") from exc
        entry = self._robots.get(parsed.netloc)
        if entry is None or self.monotonic() - entry.fetched_at_monotonic > ROBOTS_TTL_S:
            entry = self._load_robots(parsed)
            self._robots[parsed.netloc] = entry
        if entry.unavailable or entry.parser is None:
            return True
        return entry.parser.can_fetch(self.user_agent, url)

    def _unavailable(self) -> _RobotsEntry:
        return _RobotsEntry(parser=None, fetched_at_monotonic=self.monotonic(), unavailable=True)

    def _load_robots(self, parsed: ParseResult) -> _RobotsEntry:
        """Fetch and parse one host's robots.txt.

        Size-capped like every other download (D-045): robots.txt comes from the same untrusted hosts,
        and the first implementation buffered whatever the server sent. Redirects are not followed
        across hosts — another site's robots.txt has no authority over this one, so an off-host redirect
        is treated as "no robots file" rather than as rules to obey.
        """
        robots_url = urlunparse((parsed.scheme, parsed.netloc, "/robots.txt", "", "", ""))
        try:
            self._wait_turn(parsed.netloc)
            request = self._client.build_request("GET", robots_url)
            response = self._client.send(request, stream=True, follow_redirects=False)
        except (httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
            log.info("polite.robots_unreachable", url=robots_url, error=str(exc))
            return self._unavailable()

        try:
            if response.is_redirect:
                location = response.headers.get("location", "")
                target_host = urlparse(str(httpx.URL(robots_url).join(location))).netloc if location else ""
                if target_host != parsed.netloc:
                    log.info("polite.robots_offhost_redirect", url=robots_url, target=target_host)
                    return self._unavailable()
                # Same-host redirect: one more hop, still capped.
                response.close()
                self._wait_turn(parsed.netloc)
                response = self._client.send(
                    self._client.build_request("GET", str(httpx.URL(robots_url).join(location))),
                    stream=True,
                    follow_redirects=False,
                )
            if response.status_code >= 400:
                # 404 means "no restrictions"; 5xx means we could not find out. Both are treated as
                # allow, which is the standard crawler convention (D-044).
                return self._unavailable()
            try:
                body = self._read_capped(response, robots_url, max_bytes=MAX_ROBOTS_BYTES)
            except ResponseTooLarge as exc:
                log.warning("polite.robots_too_large", url=robots_url, error=str(exc))
                return self._unavailable()
        except (httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
            log.info("polite.robots_unreachable", url=robots_url, error=str(exc))
            return self._unavailable()
        finally:
            response.close()

        parser = urllib.robotparser.RobotFileParser()
        parser.parse(body.decode("utf-8", errors="replace").splitlines())
        return _RobotsEntry(parser=parser, fetched_at_monotonic=self.monotonic())

    # ------------------------------------------------------------------ the request
    def get(self, url: str, **kwargs: Any) -> FetchResponse:
        """One polite GET (see :meth:`request`)."""
        return self.request("GET", url, **kwargs)

    def post(self, url: str, form: Mapping[str, str], **kwargs: Any) -> FetchResponse:
        """One polite form POST. Only the backfill's ASP.NET postback (RBI circular index, source-notes V3) uses it;
        everything else about the request - robots.txt, spacing, retries, the breaker - is the GET path's."""
        return self.request("POST", url, form=form, **kwargs)

    def request(
        self,
        method: str,
        url: str,
        *,
        form: Mapping[str, str] | None = None,
        etag: str | None = None,
        last_modified: str | None = None,
        headers: Mapping[str, str] | None = None,
        source_key: str | None = None,
        allowed_hosts: set[str] | None = None,
    ) -> FetchResponse:
        """One polite request.

        Args:
            etag / last_modified: send a conditional GET. The caller decides — see the module docstring.
            source_key: attributes failures to a source's circuit breaker. ``None`` disables the breaker
                for this call (used by the probe, which must report a failure rather than trip on it).
            allowed_hosts: §10 SSRF hygiene. When given, the URL *and* every redirect target must be in
                it. ``None`` means unrestricted; no source configures a list yet.

        Raises:
            CircuitOpen, RobotsDisallowed, HostNotAllowed, ResponseTooLarge, InvalidRequestURL,
            FetchError. Every one of them is a :class:`FetchError`, so one `except` suffices.
        """
        try:
            host = urlparse(url).netloc
        except ValueError as exc:
            # A malformed IPv6 literal raises out of the stdlib. Everything this method can fail with
            # must be a FetchError, or `sources probe --all` dies on one bad scraped href (D-047).
            raise InvalidRequestURL(f"{url}: unparseable URL: {exc}") from exc
        if not host:
            raise InvalidRequestURL(f"{url}: URL has no host (is it relative?)")
        if allowed_hosts is not None and host not in allowed_hosts:
            raise HostNotAllowed(f"{host} is not in the allow-list for this source")

        if source_key is not None and self.breaker_state(source_key).is_open(self.now()):
            until = self.breaker_state(source_key).degraded_until
            raise CircuitOpen(f"{source_key} is degraded until {until:%Y-%m-%d %H:%M:%S%z}")

        if not self.robots_allows(url):
            log.warning("polite.robots_disallowed", url=url, source_key=source_key)
            raise RobotsDisallowed(f"robots.txt disallows {url}")

        request_headers = dict(headers or {})
        if etag:
            request_headers["If-None-Match"] = etag
        if last_modified:
            request_headers["If-Modified-Since"] = last_modified

        started = self.monotonic()
        try:
            response, body = self._attempt(url, request_headers, allowed_hosts, method, form)
        except InvalidRequestURL:
            raise  # our URL is wrong, not the source; see InvalidRequestURL
        except FetchError:
            self._record_failure(source_key)
            raise

        if allowed_hosts is not None and urlparse(str(response.url)).netloc not in allowed_hosts:
            # Unreachable if _resolve_redirects did its job; kept so a future refactor cannot quietly
            # remove the guarantee without a test failing.
            self._record_failure(source_key)
            raise HostNotAllowed(f"final URL {response.url} is not in the allow-list")

        self._record_success(source_key)
        return FetchResponse(
            url=url,
            final_url=str(response.url),
            status_code=response.status_code,
            content=body,
            headers={k.lower(): v for k, v in response.headers.items()},
            elapsed_ms=int((self.monotonic() - started) * 1000),
        )

    def _attempt(
        self,
        url: str,
        headers: dict[str, str],
        allowed_hosts: set[str] | None = None,
        method: str = "GET",
        form: Mapping[str, str] | None = None,
    ) -> tuple[httpx.Response, bytes]:
        """Issue the request with §4.2's retry policy: 3 attempts, exponential 2-30 s, 429/5xx only."""

        def _before_sleep(state: RetryCallState) -> None:
            log.info("polite.retrying", url=url, attempt=state.attempt_number)

        retrying = Retrying(
            stop=stop_after_attempt(self.max_attempts),
            wait=wait_exponential(multiplier=2, min=2, max=30),
            retry=retry_if_exception_type(_Retryable),
            sleep=self.sleep,
            reraise=True,
            before_sleep=_before_sleep,
        )
        try:
            return retrying(self._once, url, headers, allowed_hosts, method, form)
        except _Retryable as exc:
            raise FetchError(f"{url}: {exc}") from exc

    def _once(
        self,
        url: str,
        headers: dict[str, str],
        allowed_hosts: set[str] | None = None,
        method: str = "GET",
        form: Mapping[str, str] | None = None,
    ) -> tuple[httpx.Response, bytes]:
        if method != "GET" and allowed_hosts is not None:
            raise InvalidRequestURL("a POST with an allow-list is not supported: redirects cannot be re-sent safely")
        response = (
            self._send(url, headers, method, form)
            if allowed_hosts is None
            else self._send_checking_every_hop(url, headers, allowed_hosts)
        )

        try:
            if response.status_code in RETRY_STATUS_CODES:
                raise _Retryable(f"HTTP {response.status_code}", status=response.status_code)
            if response.status_code == 304:
                return response, b""
            if response.status_code >= 400:
                raise FetchError(f"{url}: HTTP {response.status_code}")
            return response, self._read_capped(response, url)
        finally:
            response.close()

    def _send(
        self, url: str, headers: dict[str, str], method: str = "GET", form: Mapping[str, str] | None = None
    ) -> httpx.Response:
        """One streamed request, redirects followed by httpx as §4.2 specifies."""
        self._wait_turn(urlparse(url).netloc)
        try:
            request = self._client.build_request(method, url, headers=headers, data=dict(form) if form else None)
            return self._client.send(request, stream=True)
        except httpx.InvalidURL as exc:
            # Not an httpx.HTTPError, so it would otherwise escape the whole retry/FetchError contract.
            raise InvalidRequestURL(f"{url}: invalid URL: {exc}") from exc
        except httpx.HTTPError as exc:
            raise _Retryable(f"transport error: {exc}") from exc
        except ValueError as exc:
            raise InvalidRequestURL(f"{url}: unparseable URL: {exc}") from exc

    def _send_checking_every_hop(
        self, url: str, headers: dict[str, str], allowed_hosts: set[str]
    ) -> httpx.Response:
        """Follow redirects by hand, validating each target *before* it is contacted (§10).

        `follow_redirects=True` on the shared client (§4.2) makes httpx walk the whole chain inside one
        `send()`, so only the final URL is ever visible to the caller. That is not an SSRF control: a
        chain like `allowed -> 169.254.169.254 -> allowed` contacts the link-local address and returns a
        clean 200. Redirects are therefore followed manually whenever an allow-list is in force — only
        then, so the client keeps the configuration §4.2 prescribes for every other request.
        """
        current = url
        for _ in range(MAX_MANUAL_REDIRECTS + 1):
            self._wait_turn(urlparse(current).netloc)
            try:
                request = self._client.build_request("GET", current, headers=headers)
                response = self._client.send(request, stream=True, follow_redirects=False)
            except httpx.InvalidURL as exc:
                raise InvalidRequestURL(f"{current}: invalid URL: {exc}") from exc
            except httpx.HTTPError as exc:
                raise _Retryable(f"transport error: {exc}") from exc
            except ValueError as exc:
                raise InvalidRequestURL(f"{current}: unparseable URL: {exc}") from exc

            if not response.is_redirect:
                return response

            location = response.headers.get("location", "")
            response.close()
            target = str(httpx.URL(current).join(location)) if location else ""
            if not target:
                raise FetchError(f"{current}: redirect with no Location header")
            target_host = urlparse(target).netloc
            if target_host not in allowed_hosts:
                # Refused *before* the request is issued, so the disallowed host is never contacted.
                raise HostNotAllowed(f"redirect to {target_host} is not in the allow-list")
            current = target
        raise FetchError(f"{url}: more than {MAX_MANUAL_REDIRECTS} redirects")

    def _read_capped(self, response: httpx.Response, url: str, max_bytes: int | None = None) -> bytes:
        """Read the body, aborting past the size cap instead of buffering an unbounded download.

        Returned rather than written back onto the response: a server that understates or omits
        `content-length` must not be able to make us buffer an unbounded body, and completing an httpx
        stream in place means assigning to a private attribute.
        """
        cap = self.max_bytes if max_bytes is None else max_bytes
        declared = response.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > cap:
            raise ResponseTooLarge(f"{url}: content-length {declared} exceeds {cap}")
        total = 0
        chunks: list[bytes] = []
        for chunk in response.iter_bytes():
            total += len(chunk)
            if total > cap:
                raise ResponseTooLarge(f"{url}: body exceeds {cap} bytes")
            chunks.append(chunk)
        return b"".join(chunks)
