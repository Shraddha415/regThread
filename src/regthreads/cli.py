"""`regthreads` command line (§9).

Every command is a thin wrapper over the same service function the scheduler calls, so a manual run and
a scheduled run are the same code path (§2.3). Commands are added as their phase lands.
"""

from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

import typer

from regthreads import __version__
from regthreads.logging import configure_logging, get_logger
from regthreads.settings import get_settings, load_dotenv_into_environ

if TYPE_CHECKING:
    from alembic.config import Config

log = get_logger(__name__)

app = typer.Typer(
    name="regthreads",
    help="Indian fintech regulatory-change monitor (RBI / NPCI / SEBI / BSE).",
    no_args_is_help=True,
    add_completion=False,
)
db_app = typer.Typer(help="Database migrations.", no_args_is_help=True)
app.add_typer(db_app, name="db")
sources_app = typer.Typer(help="Source registry and probing (§4).", no_args_is_help=True)
app.add_typer(sources_app, name="sources")
llm_app = typer.Typer(help="LLM access through LiteLLM (§5.6).", no_args_is_help=True)
app.add_typer(llm_app, name="llm")
extract_app = typer.Typer(help="Extraction stages (§5).", no_args_is_help=True)
app.add_typer(extract_app, name="extract")
pipeline_app = typer.Typer(help="The chained pipeline (§2.2).", no_args_is_help=True)
app.add_typer(pipeline_app, name="pipeline")
link_app = typer.Typer(help="Linking (§6).", no_args_is_help=True)
app.add_typer(link_app, name="link")
features_app = typer.Typer(help="Feature switches: turn pipeline capabilities on and off.", no_args_is_help=True)
app.add_typer(features_app, name="features")


@app.callback()
def main(
    json_logs: bool = typer.Option(False, "--json-logs", help="Emit JSON lines instead of console output."),
) -> None:
    """Process-wide setup, run before every command."""
    # Export .env for variables the application never reads itself but LiteLLM does (§5.6, D-012).
    load_dotenv_into_environ()
    try:
        settings = get_settings()
    except Exception as exc:  # a malformed .env must name itself, not dump a pydantic traceback
        typer.secho(f"invalid configuration (check .env):\n{exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    # §NFR-6: containers emit JSON. A tty gets the readable renderer; anything else -- a container, a
    # pipe, a CI log -- gets JSON, because that is where the logs are read by machine.
    configure_logging(settings.log_level, json_output=json_logs or not sys.stderr.isatty())


def _repo_root() -> Path:
    """The directory holding alembic.ini.

    Searched from the current directory upwards, then from the installed package, so the CLI works from
    anywhere in the tree and from ``/app`` inside the container.
    """
    for base in (Path.cwd(), *Path.cwd().parents, Path(__file__).resolve().parents[2]):
        if (base / "alembic.ini").is_file():
            return base
    raise typer.BadParameter(
        "alembic.ini not found. Run this from the repository root, or from /app inside the container."
    )


def _alembic_config() -> Config:
    """Alembic configuration. Imported lazily: Alembic is slow and most commands do not need it."""
    from alembic.config import Config

    root = _repo_root()
    cfg = Config(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root / "alembic"))
    return cfg


@db_app.command("upgrade")
def db_upgrade(revision: str = typer.Argument("head", help="Target revision.")) -> None:
    """Apply migrations (`alembic upgrade head`)."""
    from alembic import command

    command.upgrade(_alembic_config(), revision)
    log.info("db.upgraded", revision=revision)


@db_app.command("downgrade")
def db_downgrade(revision: str = typer.Argument(..., help="Target revision, e.g. -1 or base.")) -> None:
    """Revert migrations."""
    from alembic import command

    command.downgrade(_alembic_config(), revision)
    log.info("db.downgraded", revision=revision)


@db_app.command("current")
def db_current() -> None:
    """Print the revision the database is on."""
    from alembic import command

    command.current(_alembic_config(), verbose=True)


@sources_app.command("sync")
def sources_sync(
    check: bool = typer.Option(False, "--check", help="Validate config/*.yaml without touching the database."),
) -> None:
    """Upsert config/*.yaml into the database (§4.4-§4.8)."""
    from regthreads.config_loader import ConfigError, load_config, sync_to_db
    from regthreads.db.engine import session

    try:
        bundle = load_config()
    except ConfigError as exc:
        typer.secho(f"config invalid: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc

    enabled = sum(s.enabled for s in bundle.sources)
    typer.echo(
        f"config ok: {len(bundle.sources)} sources ({enabled} enabled), "
        f"{len(bundle.companies)} companies, {len(bundle.entity_types)} entity types"
    )
    if check:
        return

    with session() as s:
        report = sync_to_db(s, bundle)
    typer.echo(str(report))
    log.info(
        "sources.synced",
        sources=report.sources.total,
        companies=report.companies.total,
        entity_types=report.entity_types.total,
    )


@sources_app.command("probe")
def sources_probe(
    key: str | None = typer.Argument(None, help="One source key. Omit with --all to probe every source."),
    probe_all: bool = typer.Option(False, "--all", help="Probe every enabled source."),
    include_disabled: bool = typer.Option(
        False, "--include-disabled", help="Also probe sources marked enabled: false in config."
    ),
    write_notes: bool = typer.Option(
        False, "--write-notes", help="Append the result to docs/source-notes.md (§13.4-11)."
    ),
    fixtures_dir: Path | None = typer.Option(None, help="Where to save fixtures (default tests/fixtures)."),
) -> None:
    """Fetch each source URL, report what came back, and save fixtures (§12 Phase 0).

    Resolves the Appendix A rows that are source facts. Rows needing a human, or `llm probe`, are listed
    as UNKNOWN at the end of the report rather than silently omitted.
    """
    from regthreads.config_loader import ConfigError, load_config
    from regthreads.fetch.http import PoliteClient
    from regthreads.fetch.probe import probe_source, render_notes_block, render_summary

    if not key and not probe_all:
        raise typer.BadParameter("give a source key, or --all")

    try:
        bundle = load_config()
    except ConfigError as exc:
        typer.secho(f"config invalid: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc

    # Resolve what the operator typed before complaining about configuration they did not: a typo'd
    # source key reported as "CONTACT_EMAIL must be set" sends them to fix the wrong thing.
    if key:
        selected = [s for s in bundle.sources if s.key == key]
        if not selected:
            raise typer.BadParameter(f"no source named {key!r}")
    else:
        selected = [s for s in bundle.sources if s.enabled or include_disabled]

    settings = get_settings()
    try:
        contact = settings.require_contact_email()
    except Exception as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc

    root = _repo_root()
    target = fixtures_dir or (root / "tests" / "fixtures")

    results = []
    with PoliteClient(contact_email=contact, repo_url=settings.repo_url) as client:
        for source in selected:
            results.append(probe_source(client, source, target))

    typer.echo(render_summary(results))

    if write_notes:
        notes = root / "docs" / "source-notes.md"
        if not notes.is_file():
            typer.secho(f"{notes} does not exist; not creating it", fg=typer.colors.RED, err=True)
            raise typer.Exit(code=2)
        stamp = dt.datetime.now(ZoneInfo(settings.tz)).strftime("%Y-%m-%d %H:%M %Z")
        with notes.open("a", encoding="utf-8") as fh:
            fh.write(render_notes_block(results, stamp))
        typer.echo(f"appended to {notes}")

    if any(r.verdict == "FAIL" for r in results):
        raise typer.Exit(code=1)


@llm_app.command("probe")
def llm_probe(
    model: str | None = typer.Option(None, "--model", help="Override LLM_MODEL for this call."),
    structured: str | None = typer.Option(
        None, "--structured", help="auto|native|prompt; overrides LLM_STRUCTURED_OUTPUT."
    ),
    no_cache: bool = typer.Option(False, "--no-cache", help="Do not attach the prompt-cache marker."),
    document: Path | None = typer.Option(None, help="File to send (default: the fixture circular)."),
    write_notes: bool = typer.Option(
        False, "--write-notes", help="Append the result to docs/source-notes.md."
    ),
) -> None:
    """One structured call through LiteLLM: auth, JSON mode, cost source, latency (§5.6).

    A diagnostic — it is not budgeted and writes no `llm_calls` row, so it needs no database and can
    run before `db upgrade`. Exits non-zero when the payload does not validate.
    """
    from regthreads.extract.llm.probe import default_document, render_notes_block, run_probe

    settings = get_settings()
    try:
        target = model or settings.require_llm_model()
    except Exception as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc

    missing = settings.missing_provider_credential(target)
    if missing:
        typer.secho(
            f"{missing} is not set, so LiteLLM cannot authenticate to the "
            f"'{target.split('/', 1)[0]}' provider.",
            fg=typer.colors.RED,
            err=True,
        )
        if missing == "GEMINI_API_KEY":
            typer.secho("Create one at https://aistudio.google.com/apikey and put it in .env.", err=True)
        raise typer.Exit(code=2)

    root = _repo_root()
    text = document.read_text(encoding="utf-8") if document else default_document(root)

    outcome = run_probe(
        model=target,
        document=text,
        structured_output=structured or settings.llm_structured_output,
        enable_prompt_cache=settings.llm_enable_prompt_cache and not no_cache,
        timeout_s=settings.llm_timeout_s,
        price_override_input_per_mtok=settings.llm_price_input_per_mtok,
        price_override_output_per_mtok=settings.llm_price_output_per_mtok,
    )
    typer.echo(outcome.render())

    if write_notes:
        notes = root / "docs" / "source-notes.md"
        if not notes.is_file():
            typer.secho(f"{notes} does not exist; not creating it", fg=typer.colors.RED, err=True)
            raise typer.Exit(code=2)
        stamp = dt.datetime.now(ZoneInfo(settings.tz)).strftime("%Y-%m-%d %H:%M %Z")
        with notes.open("a", encoding="utf-8") as fh:
            fh.write(render_notes_block(outcome, stamp))
        typer.echo(f"appended to {notes}")

    if not outcome.ok:
        raise typer.Exit(code=1)


@app.command("fetch")
def fetch(key: str = typer.Argument(..., help="Source key, e.g. rbi_notifications.")) -> None:
    """One fetch run for one source (§4.1). Needs CONTACT_EMAIL and a prior `sources sync`."""
    from regthreads.fetch.service import fetch_source

    try:
        report = fetch_source(key)
    except Exception as exc:  # ConfigError (no contact email) and LookupError (no such source)
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    typer.echo(
        f"{report.source_key}: {report.status} — seen {report.items_seen}, new {report.items_new}, "
        f"already known {report.items_known}, duplicates {report.duplicates}, errors {len(report.errors)}"
    )
    for error in report.errors:
        typer.secho(f"  {error}", fg=typer.colors.YELLOW, err=True)
    if report.status == "error":
        raise typer.Exit(code=1)


@app.command("parse")
def parse(limit: int = typer.Option(200, help="Most documents to parse in this run.")) -> None:
    """Turn downloaded documents into text (§2.3). Retention is applied here."""
    from regthreads.db.engine import session
    from regthreads.parse import runner

    with session() as s:
        result = runner.run(s, data_dir=get_settings().data_dir, limit=limit)
    typer.echo(result.report.summary())


@extract_app.command("rules")
def extract_rules(limit: int = typer.Option(200, help="Most events to process in this run.")) -> None:
    """Run the deterministic extraction rules over pending events (§5.1-§5.5)."""
    from regthreads.db.engine import session
    from regthreads.extract.rules import runner

    with session() as s:
        report = runner.run(s, limit=limit)
    typer.echo(report.summary())


@extract_app.command("llm")
def extract_llm(
    limit: int = typer.Option(20, help="Most events to process (or to show with --dry-run)."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print the prompt and the estimated cost; call nothing."),
) -> None:
    """The language-model extraction stage (§5.6). Budgeted: stops cleanly when a cap would be crossed."""
    from regthreads.db.engine import session
    from regthreads.extract.llm import runner

    settings = get_settings()
    try:
        settings.require_llm_model()
    except Exception as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    with session() as s:
        if dry_run:
            planned = runner.plan(s, settings, limit)
            if not planned:
                typer.echo("nothing to extract: no rules_done event is waiting for the model.")
                return
            typer.echo(f"model: {settings.llm_model}   events: {len(planned)}\n")
            typer.echo("=== SYSTEM PROMPT (shared by every call) ===\n" + planned[0].system)
            for p in planned:
                est = f"${p.estimate_usd:.4f}" if p.estimate_usd is not None else "unknown (no price)"
                typer.echo(f"\n=== {p.event.id}  {p.event.issuer}  {p.event.title[:80]}  est. {est} ===\n{p.user}")
            total = runner.estimated_usd(planned)
            typer.echo(f"\nestimated total: {f'${total:.4f}' if total is not None else 'unknown'}   (no call was made)")
            return
        report = runner.run(s, settings=settings, limit=limit)
    typer.echo(report.summary())


eval_app = typer.Typer(help="Gold-set evaluation (§11).", no_args_is_help=True)
app.add_typer(eval_app, name="eval")


@eval_app.command("run")
def eval_run(
    stage: str = typer.Option("final", help="rules | llm | final"),
    gold_path: Path = typer.Option(Path("tests/gold/gold_v1.jsonl"), "--gold", help="The gold JSONL file."),
) -> None:
    """Score extraction against the gold set (§11.2). An empty gold set is reported as such, never as 100 %."""
    from regthreads.db.engine import session
    from regthreads.eval import gold, metrics
    from regthreads.extract.llm.client import call_llm

    if stage not in metrics.STAGES:
        raise typer.BadParameter(f"stage must be one of {', '.join(metrics.STAGES)}")
    try:
        items = gold.load(gold_path)
    except gold.GoldError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    with session() as s:
        report = metrics.evaluate(s, items, stage, settings=get_settings(), caller=call_llm)
    typer.echo(report.render())
    if report.empty or not report.matched:
        raise typer.Exit(code=1)


@app.command("embed")
def embed_command(
    limit: int = typer.Option(256, help="Most events to embed in this run."),
    download: bool = typer.Option(False, "--download", help="Allow fastembed to download the model (~130 MB)."),
) -> None:
    """Write `event_embeddings` (§6.5). Never downloads the model unless --download is given."""
    from regthreads.db.engine import session
    from regthreads.embed import model, runner

    embedder = model.load_embedder(allow_download=download)
    with session() as s:
        report = runner.run(s, embedder=embedder, limit=limit)
    typer.echo(report.summary())


@link_app.command("run")
def link_run() -> None:
    """Announcement pairing (§6.3) then similarity edges (§6.5)."""
    from regthreads.db.engine import session
    from regthreads.link import pairing, similarity

    for stage in (pairing.run, similarity.run):
        with session() as s:
            typer.echo(stage(s).summary())


threads_app = typer.Typer(help="Story threads (§6.6).", no_args_is_help=True)
app.add_typer(threads_app, name="threads")


@threads_app.command("run")
def threads_run() -> None:
    """Assign unthreaded and changed events to threads (the incremental stage)."""
    from regthreads.db.engine import session
    from regthreads.extract.llm import thread_summary  # noqa: F401
    from regthreads.link import threads

    with session() as s:
        typer.echo(threads.run(s).summary())


@threads_app.command("rebuild")
def threads_rebuild() -> None:
    """Recompute every thread from strong edges, keeping existing thread ids where possible (F084)."""
    from regthreads.db.engine import session
    from regthreads.link import threads

    with session() as s:
        typer.echo(threads.rebuild(s).summary())


@threads_app.command("split")
def threads_split(
    thread_id: str = typer.Argument(..., help="The thread to split."),
    event_ids: list[str] = typer.Argument(..., help="Event ids to move into a new thread."),
) -> None:
    """Move events into a new thread rooted on the earliest fact event among them; the crossing edges are suppressed."""
    import uuid

    from regthreads.db.engine import session
    from regthreads.link import threads

    try:
        with session() as s:
            new = threads.split(s, uuid.UUID(thread_id), [uuid.UUID(e) for e in event_ids])
            typer.echo(f"new thread {new.id}: {new.title}")
    except (ValueError, threads.SplitError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc


@threads_app.command("backtest")
def threads_backtest(since: str = typer.Option("2025-09-01", help="Root published on or after this IST date.")) -> None:
    """Report on the database: multi-issuer threads by month, unresolved citations, refused merges (§11.4)."""
    import datetime as _dt

    from regthreads.db.engine import session
    from regthreads.link import threads

    day = _dt.date.fromisoformat(since)
    with session() as s:
        typer.echo(threads.backtest(s, day).render(day))


@eval_app.command("freshness")
def eval_freshness(days: int = typer.Option(30, min=1, help="Look at documents captured in the last N days.")) -> None:
    """How long after publication RBI and NPCI documents were captured (§11.3). Exit 1 unless it passes."""
    from regthreads.db.engine import session
    from regthreads.eval import freshness

    with session() as s:
        report = freshness.measure(s, days)
    typer.echo(report.render())
    if not report.passed:
        raise typer.Exit(code=1)


@threads_app.command("confirm")
def threads_confirm(thread_id: str = typer.Argument(..., help="A multi-issuer thread you have checked.")) -> None:
    """Record that a person confirmed a thread is correct; `threads backtest` counts these."""
    import uuid

    from regthreads.db.engine import session
    from regthreads.db.repo import pipeline_state
    from regthreads.db.repo import threads as threads_repo

    try:
        ident = uuid.UUID(thread_id)
    except ValueError as exc:
        raise typer.BadParameter("not a thread id") from exc
    with session() as s:
        if threads_repo.get(s, ident) is None:
            typer.secho("no such thread", fg=typer.colors.RED, err=True)
            raise typer.Exit(code=1)
        typer.echo("confirmed" if pipeline_state.confirm_thread(s, str(ident)) else "already confirmed")


@app.command("health")
def health_command() -> None:
    """The hourly health run once (§8.2): staleness, breaker, budget, parse failures, then alert delivery."""
    from regthreads.db.engine import session
    from regthreads.health import runner

    with session() as s:
        typer.echo(runner.run(s).summary())


@app.command("prune")
def prune_command() -> None:
    """Delete fetch history older than 90 days, keeping each source's latest rows (§3.3)."""
    from regthreads.db.engine import session
    from regthreads.maintenance import prune

    with session() as s:
        typer.echo(prune.run(s).summary())


def _backfill_gate() -> None:
    from regthreads import features
    from regthreads.db.engine import session

    with session() as s:
        if not features.is_enabled(s, "backfill"):
            message = "the 'backfill' switch is off: `regthreads features enable backfill` first"
            typer.secho(message, fg=typer.colors.RED, err=True)
            raise typer.Exit(code=1)


@app.command("backfill")
def backfill_command(
    key: str = typer.Argument(..., help="Source key, e.g. rbi_circular_index."),
    years: list[int] = typer.Option([], "--year", help="Archive year to walk (repeat for several). RBI index only."),
) -> None:
    """Pull a source's history through the normal driver (§12 Phase 5). Off unless the 'backfill' switch is on."""
    from regthreads.fetch import backfill
    from regthreads.fetch.service import make_client

    settings = get_settings()
    try:
        with make_client() as client:
            report = backfill.run(key, client=client, data_dir=settings.data_dir, years=years or None)
    except backfill.BackfillRefused as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"{key}: {report.status}, {report.items_seen} seen, {report.items_new} new")
    if report.status == "error":
        raise typer.Exit(code=1)


@extract_app.command("batch-submit")
def extract_batch_submit(
    limit: int = typer.Option(500, min=1, help="Most documents in this batch."),
    daily_budget: float | None = typer.Option(None, "--daily-budget", min=0, help="USD cap for this run only."),
) -> None:
    """Extract with the LLM_BATCH_BACKEND backend, oldest first (§5.6 backfill). Off unless 'backfill' is on."""
    from regthreads.db.engine import session
    from regthreads.extract.llm import batch

    _backfill_gate()
    settings = get_settings()
    if daily_budget is not None:
        settings = settings.model_copy(update={"llm_daily_budget_usd": daily_budget})
    try:
        backend = batch.get_backend(settings.llm_batch_backend)
        with session() as s:
            sub = backend.submit(s, settings, limit=limit)
    except batch.NotVerified as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc
    note = f" [{sub.note}]" if sub.note else ""
    typer.echo(f"batch {sub.batch_id} ({backend.name}): {sub.request_count} document(s){note}")


@extract_app.command("batch-poll")
def extract_batch_poll() -> None:
    """Check every batch still in progress and apply the finished ones (§5.6)."""
    from regthreads.db.engine import session
    from regthreads.db.repo import llm as llm_repo
    from regthreads.extract.llm import batch

    _backfill_gate()
    settings = get_settings()
    try:
        with session() as s:
            pending = llm_repo.batches(s, "in_progress")
            for row in pending:
                done = batch.get_backend(row.backend).poll(s, row)
                typer.echo(f"batch {row.id} ({row.backend}): {'ended' if done else 'still in progress'}")
            if not pending:
                typer.echo(f"no batch in progress (backend {settings.llm_batch_backend})")
    except batch.NotVerified as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc


@sources_app.command("discover-newsrooms")
def sources_discover_newsrooms(
    urls: list[str] = typer.Argument(..., help="Newsroom or press pages to scan for RSS/Atom links."),
) -> None:
    """Print the feed links each page advertises, so a human can pick one for config/sources.yaml (§4.3).

    One polite fetch per page. Never run by the test suite or by the build agent.
    """
    from regthreads.fetch.discover import find_feed_links
    from regthreads.fetch.service import make_client

    with make_client() as client:
        for url in urls:
            response = client.get(url)
            feeds = find_feed_links(response.content, response.final_url)
            typer.echo(f"{url}: {', '.join(feeds) if feeds else 'no feed link found'}")


@app.command("digest")
def digest_command(
    dry_run: bool = typer.Option(False, "--dry-run", help="Print the Markdown; store and send nothing."),
    date: str | None = typer.Option(None, "--date", help="IST date, YYYY-MM-DD (default today)."),
) -> None:
    """Build today's digest (§8.1): store it once per IST date, then deliver on configured channels."""
    from regthreads.db.engine import session
    from regthreads.digest import service

    try:
        day = dt.date.fromisoformat(date) if date else None
    except ValueError as exc:
        raise typer.BadParameter("--date must look like 2026-11-29") from exc
    with session() as s:
        if dry_run:
            typer.echo(service.preview(s, day))
            return
        result = service.run(s, day=day)
    if result.stage.skipped:
        typer.echo("digest: switched off")
        return
    sent = "; ".join(result.sent.lines()) or "nothing to send"
    typer.echo(f"digest: {'built' if result.created else 'already built'}; {sent}")


@pipeline_app.command("tick")
def pipeline_tick(health: bool = typer.Option(False, "--health", help="Also run the health checks (§8.2).")) -> None:
    """parse → rules → citations, once (§2.2). Reports which stages ran."""
    from regthreads import pipeline

    report = pipeline.tick(with_health=health)
    for line in report.lines():
        typer.echo(line)
    if not report.ok:
        raise typer.Exit(code=1)


@link_app.command("resolve-pending")
def link_resolve_pending() -> None:
    """Retry every unresolved citation against the aliases we now hold (§6.2)."""
    from regthreads.db.engine import session
    from regthreads.link import citations

    with session() as s:
        report = citations.resolve_pending(s)
    typer.echo(report.summary())


@features_app.command("list")
def features_list() -> None:
    """Every switch, whether it is on, and what it does."""
    from regthreads import features
    from regthreads.db.engine import session

    with session() as s:
        rows = features.listing(s)
    for feature, enabled in rows:
        typer.echo(f"{'on ' if enabled else 'off'}  {feature.key:<16} {feature.label} — {feature.description}")


def _flip(key: str, enabled: bool) -> None:
    from regthreads import features
    from regthreads.db.engine import session

    try:
        with session() as s:
            feature = features.set_enabled(s, key, enabled)
    except features.UnknownFeature as exc:
        typer.secho(str(exc.args[0]), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    typer.echo(f"{feature.key}: {'on' if enabled else 'off'} ({feature.label})")


@features_app.command("enable")
def features_enable(key: str = typer.Argument(..., help="Feature key; see `features list`.")) -> None:
    """Switch a capability on."""
    _flip(key, True)


@features_app.command("disable")
def features_disable(key: str = typer.Argument(..., help="Feature key; see `features list`.")) -> None:
    """Switch a capability off. Its stage logs that it was skipped and does nothing."""
    _flip(key, False)


@app.command("serve")
def serve(
    host: str | None = typer.Option(None, help="Override API_HOST."),
    port: int | None = typer.Option(None, help="Override API_PORT."),
    reload: bool = typer.Option(False, "--reload", help="Auto-reload on code changes (development)."),
) -> None:
    """Run the API and UI (§7)."""
    import uvicorn

    settings = get_settings()
    uvicorn.run(
        "regthreads.api.app:app",
        # `is None`, not `or`: --port 0 and --host "" are meaningful values, not absences.
        host=settings.api_host if host is None else host,
        port=settings.api_port if port is None else port,
        reload=reload,
        log_config=None,  # structlog owns logging (§NFR-6)
    )


@app.command("scheduler")
def scheduler() -> None:
    """Run the APScheduler process (§2.4)."""
    from regthreads import scheduler as scheduler_module

    scheduler_module.run()


@app.command("version")
def version() -> None:
    """Print the package version."""
    typer.echo(__version__)


if __name__ == "__main__":  # pragma: no cover
    app()
