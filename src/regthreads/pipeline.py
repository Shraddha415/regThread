"""`pipeline tick` (§2.2, §2.4): parse → rules → llm → embed → link → thread, as one job.

Phase 2 adds *extract-llm*, skipped with a reason when no `LLM_MODEL` is set. Phases 3-4 add *embed* and *thread*; the
tick's shape does not change. Each stage runs in its own transaction, so a crash in one is recorded and
the stages after it still run — they are independent functions of database state (§2.2). The heartbeat
that ``/health`` reads (`pipeline_state['pipeline.tick']`) is written **only if every stage finished**: a
tick that crashed must not look healthy.

A stage whose feature switch is off logs that it was skipped and returns cleanly; the tick's report says
which stages ran.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy.orm import Session

from regthreads.db.engine import session as default_session
from regthreads.db.repo import pipeline_state
from regthreads.embed import runner as embed_runner
from regthreads.embed.model import Embedder
from regthreads.extract.llm import runner as llm_runner
from regthreads.extract.llm import thread_summary
from regthreads.extract.llm.client import call_llm
from regthreads.extract.rules import runner as rules_runner
from regthreads.health import runner as health_runner
from regthreads.ist import IST
from regthreads.link import citations, companies, pairing, similarity, threads
from regthreads.logging import get_logger
from regthreads.parse import runner as parse_runner
from regthreads.settings import Settings, get_settings
from regthreads.stage import StageReport

log = get_logger(__name__)

SessionFactory = Callable[[], AbstractContextManager[Session]]


@dataclass
class TickReport:
    stages: list[StageReport] = field(default_factory=list)
    errors: dict[str, str] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.errors

    @property
    def ran(self) -> list[str]:
        return [s.stage for s in self.stages if s.ran]

    def lines(self) -> list[str]:
        out = [s.summary() for s in self.stages]
        out += [f"{name}: FAILED — {err}" for name, err in self.errors.items()]
        return out


def _digest_stage(session: Session, settings: Settings | None) -> StageReport:
    """Catch-up: build today's digest if the digest hour has passed and it does not exist yet. The 08:00 cron job
    (`scheduler.digest_job`) is the normal path; this covers a scheduler that was down at 08:00."""
    from regthreads.digest import service

    settings = settings or get_settings()
    now = dt.datetime.now(dt.UTC)
    if now.astimezone(IST).hour < settings.digest_hour_ist:
        return StageReport("digest", counts={"built": 0}, note="before the digest hour")
    return service.run(session, now=now, settings=settings).stage


def tick(
    *,
    data_dir: Path | None = None,
    session_factory: SessionFactory = default_session,
    settings: Settings | None = None,
    llm_caller: llm_runner.Caller | None = None,
    llm_limit: int = 50,
    embedder: Embedder | None = None,
    with_digest: bool = False,
    with_health: bool = False,
) -> TickReport:
    root = data_dir or get_settings().data_dir
    report = TickReport()
    transient: dict[uuid.UUID, str] = {}

    def stage(name: str, body: Callable[[Session], StageReport]) -> None:
        try:
            with session_factory() as s:
                report.stages.append(body(s))
        except Exception as exc:
            log.exception("pipeline.stage_failed", stage=name)
            report.errors[name] = f"{type(exc).__name__}: {exc}"

    def parse(s: Session) -> StageReport:
        result = parse_runner.run(s, data_dir=root)
        transient.update(result.transient_texts)
        return result.report

    stage("parse", parse)
    stage("extract_rules", lambda s: rules_runner.run(s, transient_texts=transient))
    stage(
        "extract_llm",
        lambda s: llm_runner.run(s, settings=settings, caller=llm_caller or call_llm, limit=llm_limit),
    )
    stage("embed", lambda s: embed_runner.run(s, embedder=embedder, settings=settings))
    stage("link_citations", citations.run)
    stage("link_companies", companies.run)
    stage("announcement_pairing", pairing.run)
    stage("similarity_links", similarity.run)
    stage("thread", threads.run)
    if with_digest:
        stage("digest", lambda s: _digest_stage(s, settings))
    stage(
        "thread_summary",
        lambda s: thread_summary.run(s, settings=settings, caller=llm_caller or call_llm, limit=llm_limit),
    )
    if with_health:  # normally its own hourly job at :05 (scheduler.health_job); this is for `pipeline tick --health`
        stage("health", lambda s: health_runner.run(s, settings=settings))

    if report.ok:
        with session_factory() as s:
            pipeline_state.set_(
                s,
                pipeline_state.TICK_KEY,
                {
                    "at": dt.datetime.now(dt.UTC).isoformat(),
                    "stages": {st.stage: {"ran": st.ran, **st.counts} for st in report.stages},
                },
            )
    log.info("pipeline.tick", ran=report.ran, errors=list(report.errors))
    return report
