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
