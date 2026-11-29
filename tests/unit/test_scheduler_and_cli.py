"""Scheduler jobs (§2.4) and the Phase 1 CLI surface. No database, no network."""

from __future__ import annotations

import datetime as dt

import pytest
from apscheduler.executors.pool import ThreadPoolExecutor
from typer.testing import CliRunner

from regthreads import scheduler
from regthreads.cli import app
from regthreads.ist import IST


def fire(after: dt.datetime) -> dt.datetime | None:
    return scheduler.fetch_trigger().get_next_fire_time(None, after + dt.timedelta(seconds=1))


def at(hour: int, minute: int) -> dt.datetime:
    return dt.datetime(2026, 9, 23, hour, minute, tzinfo=IST)


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (at(7, 45), at(8, 0)),  # hourly overnight, then every 30 minutes from 08:00
        (at(8, 0), at(8, 30)),
        (at(12, 10), at(12, 30)),
        (at(21, 45), at(22, 0)),
        (at(22, 10), at(23, 0)),  # after 22:00 it is hourly again
        (at(23, 10), dt.datetime(2026, 9, 24, 0, 0, tzinfo=IST)),
        (at(3, 10), at(4, 0)),
    ],
)
def test_the_fetch_cadence_is_half_hourly_by_day_and_hourly_by_night(now: dt.datetime, expected: dt.datetime) -> None:
    assert fire(now) == expected


def test_the_scheduler_registers_a_job_per_phase_1_source_and_the_tick() -> None:
    jobs = {job.id: job for job in scheduler.build_scheduler().get_jobs()}
    assert set(jobs) == {
        "fetch:rbi_notifications", "fetch:rbi_press_releases", "fetch:rbi_circular_index", "fetch:rbi_drafts",
        "fetch:sebi_rss", "pipeline.tick", "digest", "source.run_requests", "health", "prune", "thread_refresh",
        "fetch:editorial_entrackr", "fetch:editorial_medianama", "fetch:editorial_finshots", "fetch:editorial_et",
    }  # fmt: skip
    assert jobs["fetch:sebi_rss"].args == ("sebi_rss",)
    assert jobs["pipeline.tick"].trigger.interval == dt.timedelta(minutes=10)  # type: ignore[attr-defined]
    # §2.4's policy, applied to every job as a default: collapse missed runs, never overlap a run with itself
    assert scheduler.JOB_DEFAULTS["coalesce"] is True and scheduler.JOB_DEFAULTS["max_instances"] == 1


def test_the_cron_triggers_carry_ist_whatever_the_machine_zone_is(monkeypatch: pytest.MonkeyPatch) -> None:
    """Found by this test: a CronTrigger instance ignores the scheduler's timezone and uses the local one."""
    import time

    monkeypatch.setenv("TZ", "America/Los_Angeles")  # the machine zone; `fetch_trigger()` reads no settings
    time.tzset()
    try:
        assert all(str(t.timezone) == "Asia/Kolkata" for t in scheduler.fetch_trigger().triggers)
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()
    built = scheduler.build_scheduler()
    fetch = next(j for j in built.get_jobs() if j.id == "fetch:sebi_rss")
    assert all(str(t.timezone) == "Asia/Kolkata" for t in fetch.trigger.triggers)  # type: ignore[attr-defined]


def test_scheduler_runs_on_ist_with_a_single_worker_so_the_client_is_never_shared_across_threads() -> None:
    built = scheduler.build_scheduler()
    assert str(built.timezone) == "Asia/Kolkata"
    executor = built._executors["default"]
    assert isinstance(executor, ThreadPoolExecutor)
    assert executor._pool._max_workers == 1  # type: ignore[attr-defined]


def test_a_source_with_no_adapter_gets_no_job() -> None:
    ids = {job.id for job in scheduler.build_scheduler().get_jobs()}
    # disabled sources get no job, whatever adapter exists for them
    assert not any("npci" in i or "bse" in i or "reddit" in i for i in ids)


def test_a_failing_job_is_logged_not_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*a: object, **k: object) -> None:
        raise RuntimeError("source exploded")

    monkeypatch.setattr("regthreads.fetch.service.fetch_source", boom)
    monkeypatch.setattr(scheduler, "_shared_client", lambda: object())
    scheduler.fetch_job("rbi_notifications")  # must not raise: a failing job must not stop the scheduler

    monkeypatch.setattr("regthreads.pipeline.tick", boom)
    scheduler.tick_job()


# --------------------------------------------------------------------------- CLI surface
@pytest.mark.parametrize(
    "args",
    [
        ["fetch", "--help"],
        ["parse", "--help"],
        ["extract", "rules", "--help"],
        ["pipeline", "tick", "--help"],
        ["link", "resolve-pending", "--help"],
        ["features", "list", "--help"],
        ["features", "enable", "--help"],
        ["features", "disable", "--help"],
        ["embed", "--help"],
        ["link", "run", "--help"],
        ["threads", "run", "--help"],
        ["threads", "rebuild", "--help"],
        ["threads", "split", "--help"],
        ["threads", "backtest", "--help"],
        ["extract", "llm", "--help"],
        ["eval", "run", "--help"],
    ],
)
def test_every_phase_1_command_exists(args: list[str]) -> None:
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    assert "Usage" in result.output


def test_fetch_without_a_contact_email_stops_with_an_actionable_message() -> None:
    """NFR-4: no real address, no request. (The unit environment has none and no database either.)"""
    result = CliRunner().invoke(app, ["fetch", "rbi_notifications"])
    assert result.exit_code == 2


def test_npci_is_hourly_by_day_and_three_hourly_by_night() -> None:
    trigger = scheduler.npci_trigger()
    after = lambda h, m: trigger.get_next_fire_time(None, at(h, m) + dt.timedelta(seconds=1))  # noqa: E731
    assert after(8, 0) == at(9, 0) and after(21, 10) == at(23, 0) and after(23, 0) == dt.datetime(2026, 9, 24, 2, 0, tzinfo=IST)
