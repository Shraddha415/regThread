"""`regthreads` command line (§9).

Every command is a thin wrapper over the same service function the scheduler calls, so a manual run and
a scheduled run are the same code path (§2.3). Commands are added as their phase lands.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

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


@app.callback()
def main(
    json_logs: bool = typer.Option(False, "--json-logs", help="Emit JSON lines instead of console output."),
) -> None:
    """Process-wide setup, run before every command."""
    # Export .env for variables the application never reads itself but LiteLLM does (§5.6, D-012).
    load_dotenv_into_environ()
    configure_logging(get_settings().log_level, json_output=json_logs)


def _alembic_config() -> Config:
    """Locate alembic.ini.

    Searched from the current directory upwards, so the CLI works from anywhere in the tree and from
    ``/app`` in the container. Imported lazily because Alembic is slow to import and most commands do
    not need it.
    """
    from alembic.config import Config

    for base in (Path.cwd(), *Path.cwd().parents, Path(__file__).resolve().parents[2]):
        candidate = base / "alembic.ini"
        if candidate.is_file():
            cfg = Config(str(candidate))
            cfg.set_main_option("script_location", str(candidate.parent / "alembic"))
            return cfg
    raise typer.BadParameter(
        "alembic.ini not found. Run this from the repository root, or from /app inside the container."
    )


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
        host=host or settings.api_host,
        port=port or settings.api_port,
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
