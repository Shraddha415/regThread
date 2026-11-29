"""Phase 5 without a database: business-hours staleness, holidays config, freshness maths, archive traversal,
the POST method, the batch backends. Every request goes to a MockTransport."""

from __future__ import annotations

import datetime as dt
from typing import Any

import httpx
import pytest
from apscheduler.triggers.cron import CronTrigger

from regthreads import scheduler
from regthreads.config_loader import ConfigError, HolidaysFile, load_holidays
from regthreads.db.models import RunStatus, Source, SourceType
from regthreads.db.repo import alerts as alerts_repo
from regthreads.db.repo.sources import SourceHealth
from regthreads.eval import freshness
from regthreads.extract.llm import batch
from regthreads.fetch.adapters.rbi import RbiCircularIndexAdapter
from regthreads.fetch.archive import RbiCircularIndexArchiveAdapter, archive_periods, postback_form
from regthreads.fetch.base import RunState, SourceView
from regthreads.fetch.http import PoliteClient
from regthreads.health import staleness
from regthreads.ist import IST
from tests.helpers import FIXTURES


def ist(day: int, hour: int, minute: int = 0, month: int = 9) -> dt.datetime:
    return dt.datetime(2026, month, day, hour, minute, tzinfo=IST)


# 2026-09-25 is a Friday, 09-26 Saturday, 09-28 Monday
# --------------------------------------------------------------------------- business hours
@pytest.mark.parametrize(
    ("start", "end", "holidays", "expected"),
    [
        (ist(25, 9), ist(25, 19), (), 10.0),
        (ist(25, 17), ist(28, 12), (), 5.0),  # Fri 17-19 is 2 h, the weekend is 0, Mon 09-12 is 3 h
        (ist(26, 10), ist(27, 18), (), 0.0),  # a weekend
        (ist(25, 20), ist(28, 8), (), 0.0),  # outside hours both ends
        (ist(25, 17), ist(28, 12), (dt.date(2026, 9, 28),), 2.0),  # Monday is a holiday
        (ist(28, 12), ist(25, 17), (), 0.0),  # backwards
        (dt.datetime(2026, 9, 25, 3, 30, tzinfo=dt.UTC), ist(25, 12), (), 3.0),  # 09:00 IST given in UTC
    ],
)
def test_business_hours_count_only_weekday_working_hours_and_skip_holidays(
    start: dt.datetime, end: dt.datetime, holidays: tuple[dt.date, ...], expected: float
) -> None:
    assert staleness.business_hours_between(start, end, holidays) == pytest.approx(expected)


def test_the_deadline_is_the_inverse_of_the_count() -> None:
    start = ist(25, 17)  # Friday 17:00
    assert staleness.business_deadline(start, 5, ()) == ist(28, 12)
    assert staleness.business_deadline(start, 5, (dt.date(2026, 9, 28),)) == ist(29, 12)  # Mon holiday: Tue
    for hours in (0.5, 2, 7.5, 31):
        deadline = staleness.business_deadline(start, hours, ())
        assert staleness.business_hours_between(start, deadline, ()) == pytest.approx(hours)


def source(kind: SourceType, gap: int = 24, cadence: int = 30) -> Source:
    return Source(
        id=1, key="s", name="s", source_type=kind, issuer="x", url="https://x.invalid", cadence_minutes=cadence,
        expected_max_gap_hours=gap, enabled=True, config={}, is_fact_source=True,
    )  # fmt: skip


def health(src: Source, *, new: dt.datetime | None, ran: dt.datetime | None = None, ok: dt.datetime | None = None,
           status: RunStatus | None = RunStatus.OK) -> SourceHealth:
    return SourceHealth(src, ran or new, status, None, ok or ran or new, new)  # fmt: skip


def test_a_regulator_is_measured_in_working_hours_and_a_news_site_in_wall_clock_hours() -> None:
    last, now = ist(25, 17), ist(28, 12)  # Friday evening to Monday noon: 67 h on the clock, 5 working hours
    assert staleness.evaluate(health(source(SourceType.REGULATOR), new=last), now).stale is False
    news = staleness.evaluate(health(source(SourceType.EDITORIAL), new=last), now)
    assert news.stale and news.stale_since == last + dt.timedelta(hours=24)
    assert news.quiet_hours == pytest.approx(67.0)


def test_a_regulator_goes_stale_when_the_working_hours_run_out() -> None:
    st = staleness.evaluate(health(source(SourceType.REGULATOR, gap=6), new=ist(25, 17)), ist(28, 14))
    assert st.stale and st.stale_since == ist(28, 13) and st.quiet_hours == pytest.approx(7.0)


def test_a_source_that_never_ran_is_not_stale_and_a_disabled_one_never_is() -> None:
    assert staleness.evaluate(health(source(SourceType.REGULATOR), new=None, status=None), ist(28, 12)).stale is False
    off = source(SourceType.EDITORIAL)
    off.enabled = False
    assert staleness.evaluate(health(off, new=ist(1, 9)), ist(28, 12)).stale is False


def test_fetch_overdue_after_three_cadences_or_when_it_never_succeeded() -> None:
    src = source(SourceType.REGULATOR, cadence=30)
    ok = health(src, new=ist(28, 9), ran=ist(28, 11), ok=ist(28, 10), status=RunStatus.ERROR)
    assert staleness.evaluate(ok, ist(28, 11, 29)).fetch_overdue is False  # 89 minutes since the last good run
    late = staleness.evaluate(ok, ist(28, 11, 31))  # 91 minutes
    assert late.fetch_overdue and "no successful fetch since 28 Sep 10:00" in (late.overdue_reason or "")
    never = SourceHealth(src, ist(28, 9), RunStatus.ERROR, "boom", None, None)
    assert staleness.evaluate(never, ist(28, 11)).fetch_overdue
    assert staleness.evaluate(SourceHealth(src, None, None, None, None, None), ist(28, 11)).fetch_overdue is False


def test_the_breaker_state_comes_from_the_source_config() -> None:
    src = source(SourceType.REGULATOR)
    src.config = {"consecutive_failures": 5, "degraded_until": (ist(28, 18)).astimezone(dt.UTC).isoformat()}
    st = staleness.evaluate(health(src, new=ist(28, 9)), ist(28, 12))
    assert st.circuit_open and st.consecutive_errors == 5 and st.degraded_until == ist(28, 18)
    assert staleness.evaluate(health(src, new=ist(28, 9)), ist(29, 12)).circuit_open is True  # 5 failures still stand


# --------------------------------------------------------------------------- holidays.yaml
def test_the_shipped_holidays_file_validates_and_is_empty_until_the_owner_fills_it() -> None:
    shipped = load_holidays()
    assert shipped.dates == frozenset()  # V15 is an owner item: nothing was invented
    assert staleness.business_hours_between(ist(25, 9), ist(25, 19), shipped.dates) == 10.0


def test_a_holiday_under_the_wrong_year_is_a_config_error(tmp_path: Any) -> None:
    (tmp_path / "holidays.yaml").write_text("holidays:\n  2026: [2027-01-26]\n")
    with pytest.raises(ConfigError, match="fall in another year"):
        load_holidays(tmp_path)
    (tmp_path / "holidays.yaml").write_text("holidays:\n  2026: [2026-01-26, 2026-08-15]\n")
    assert load_holidays(tmp_path).dates == {dt.date(2026, 1, 26), dt.date(2026, 8, 15)}
    assert HolidaysFile().dates == frozenset() and load_holidays(tmp_path / "nowhere").dates == frozenset()


# --------------------------------------------------------------------------- alert fingerprints (D-070)
def test_the_budget_warning_and_the_exhausted_alert_have_different_fingerprints() -> None:
    from regthreads.db.models import AlertKind

    day = dt.date(2026, 9, 25)
    warn = alerts_repo.fingerprint(AlertKind.BUDGET, alerts_repo.BUDGET_WARNING, day)
    spent = alerts_repo.fingerprint(AlertKind.BUDGET, alerts_repo.BUDGET_EXHAUSTED, day)
    assert warn != spent and warn == "budget:warning:2026-09-25"


# --------------------------------------------------------------------------- freshness maths
def test_percentiles_are_nearest_rank_and_the_report_passes_or_fails_on_the_targets() -> None:
    assert freshness.percentile([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 0.5) == 5
    assert freshness.percentile([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 0.95) == 10
    minutes = [60.0 * m for m in (5, 10, 20, 30, 45)]
    good = freshness.FreshnessReport(30, tuple(minutes))
    assert good.passed and "result: PASS" in good.render() and "documents: 5" in good.render()
    slow = freshness.FreshnessReport(30, (*minutes, 7 * 3600.0))
    assert not slow.passed and slow.over_6h == 1 and "result: FAIL" in slow.render()
    p95 = freshness.FreshnessReport(30, tuple([60.0 * 100] * 20))  # nothing over 6 h, but p95 = 100 min
    assert not p95.passed
    empty = freshness.FreshnessReport(30, ())
    assert not empty.passed and "not a pass" in empty.render()


# --------------------------------------------------------------------------- POST and the archive
def client_for(handler: Any) -> PoliteClient:
    return PoliteClient(contact_email="t@example.invalid", transport=httpx.MockTransport(handler), sleep=lambda s: None)


INDEX = (FIXTURES / "rbi_circular_index" / "listing.html").read_bytes()
INDEX_URL = "https://www.rbi.org.in/scripts/BS_CircularIndexDisplay.aspx"


def test_post_sends_a_form_body_through_the_same_polite_path() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        seen.append(request)
        return httpx.Response(200, content=b"ok")

    resp = client_for(handler).post("https://x.invalid/form", {"a": "1", "b": "two words"})
    assert resp.content == b"ok" and seen[0].method == "POST"
    assert seen[0].content == b"a=1&b=two+words" and seen[0].headers["content-type"] == "application/x-www-form-urlencoded"
    assert "User-Agent" in seen[0].headers  # identity headers like any other request


def test_the_postback_form_carries_every_hidden_field_back_with_the_year_set() -> None:
    form = postback_form(INDEX, 2024)
    assert form["hdnYear"] == "2024" and form["hdnMonth"] == "0"
    assert form["__VIEWSTATE"].startswith("/wEP") and form["__EVENTVALIDATION"].startswith("/wEd")
    assert form["__VIEWSTATEGENERATOR"] == "D6E3A03A"
    assert form["UsrFontCntr$btn"] == ""  # the hidden submit button is what makes ASP.NET run the handler
    with pytest.raises(ValueError, match="markup changed"):
        postback_form(b"<html><body>no form</body></html>", 2024)
    with pytest.raises(ValueError, match="__VIEWSTATE"):
        postback_form(b"<html><body><form></form></body></html>", 2024)


def test_the_archive_tree_lists_every_year_and_month() -> None:
    periods = archive_periods(INDEX)
    assert (2026, 0) in periods and (2026, 9) in periods and len(periods) == len(set(periods)) > 12


def view() -> SourceView:
    return SourceView(
        id=1, key="rbi_circular_index", source_type=SourceType.REGULATOR, issuer="RBI", url=INDEX_URL,
        retention="full", is_fact_source=True,
        config={"table_selector": "table.tablebg", "row_link_selector": "td:first-child a.link2"},
    )  # fmt: skip


def test_the_archive_walks_one_post_per_year_and_deduplicates() -> None:
    posts: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if request.method == "POST":
            fields = dict(httpx.QueryParams(request.content.decode()))
            posts.append(fields)
            older = INDEX.replace(b"?Id=", b"?Id=" + fields["hdnYear"].encode())  # distinct ids per year
            return httpx.Response(200, content=older)
        return httpx.Response(200, content=INDEX)

    live = RbiCircularIndexAdapter().parse_rows(INDEX, view())
    assert len(live) == 21
    items = RbiCircularIndexArchiveAdapter([2025, 2024]).list_items(client_for(handler), view(), RunState())
    assert [p["hdnYear"] for p in posts] == ["2025", "2024"] and all(p["hdnMonth"] == "0" for p in posts)
    assert len(items) == 21 * 3 == len({i.doc_url for i in items})
    again = RbiCircularIndexArchiveAdapter([2025, 2025]).list_items(client_for(handler), view(), RunState())
    assert len(again) == 42  # the live page plus one distinct year, however often a year is named


# --------------------------------------------------------------------------- batch backends
@pytest.mark.parametrize("name", ["vertex", "anthropic"])
def test_the_provider_batch_backends_are_stubs_that_say_why(name: str) -> None:
    backend = batch.get_backend(name)
    with pytest.raises(batch.NotVerified, match=r"not verified.*VERIFY.*sequential"):
        backend.submit(None, None, limit=1)  # type: ignore[arg-type]
    with pytest.raises(batch.NotVerified):
        backend.poll(None, None)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="unknown batch backend"):
        batch.get_backend("carrier-pigeon")


def test_the_sequential_backend_spaces_calls_by_the_requested_rate() -> None:
    clock = [0.0]
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        clock[0] += seconds

    calls: list[float] = []
    backend = batch.SequentialBackend(lambda **kw: calls.append(clock[0]) or ({}, None), sleep=sleep, monotonic=lambda: clock[0])  # type: ignore[arg-type,return-value]
    call = backend._throttled(20)  # 20 requests a minute: 3 s apart
    for _ in range(3):
        call()
        clock[0] += 1.0  # the call itself took a second
    assert slept == [2.0, 2.0] and calls == [0.0, 3.0, 6.0]


# --------------------------------------------------------------------------- scheduler
def test_health_runs_hourly_at_five_past_and_prune_nightly_in_ist() -> None:
    jobs = {job.id: job for job in scheduler.build_scheduler().get_jobs()}
    health, prune = jobs["health"].trigger, jobs["prune"].trigger
    assert isinstance(health, CronTrigger) and isinstance(prune, CronTrigger)
    assert str(health.fields[health.FIELD_NAMES.index("minute")]) == "5"
    assert str(health.fields[health.FIELD_NAMES.index("hour")]) == "*" and str(health.timezone) == "Asia/Kolkata"
    assert str(prune.fields[prune.FIELD_NAMES.index("hour")]) == "3" and str(prune.timezone) == "Asia/Kolkata"
