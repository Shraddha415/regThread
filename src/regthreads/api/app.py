"""FastAPI application factory (§7, §9).

`GET /health` is what the Phase 0 Definition of Done measures (*"`docker compose up` → /health 200"*).
`/api/v1/*` (`api/v1.py`) and the Jinja pages (`api/pages.py`) are mounted below; the §7 error envelope
is installed by `api/errors.py`.
"""

from __future__ import annotations

import datetime as dt
import sys
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from regthreads import __version__
from regthreads.db.engine import session
from regthreads.db.repo import pipeline_state
from regthreads.logging import configure_logging, get_logger
from regthreads.settings import get_settings, load_dotenv_into_environ

log = get_logger(__name__)

#: §7: a tick older than this makes the service unhealthy.
TICK_STALE_AFTER = dt.timedelta(minutes=60)


def _health() -> tuple[int, dict[str, Any]]:
    """§7: ``200 {"status":"ok","db":"ok","last_pipeline_tick": ts}``, ``503`` when the database is
    unreachable or the last tick is older than 60 minutes.

    §7 does not say what to return before any tick has ever run. A never-run pipeline is **not** stale:
    on a fresh install the scheduler has not started yet, and reporting 503 would make Phase 0's own
    Definition of Done unreachable. `last_pipeline_tick` is then ``null`` — see `decision.md` D-028.
    """
    try:
        with session() as s:
            s.execute(text("select 1"))
            last_tick = pipeline_state.get_updated_at(s, pipeline_state.TICK_KEY)
    except Exception as exc:
        log.error("health.db_unreachable", error=str(exc))
        return 503, {"status": "error", "db": "unreachable", "last_pipeline_tick": None}

    body: dict[str, Any] = {
        "status": "ok",
        "db": "ok",
        "last_pipeline_tick": last_tick.isoformat() if last_tick else None,
    }
    if last_tick is not None and dt.datetime.now(dt.UTC) - last_tick > TICK_STALE_AFTER:
        body["status"] = "stale"
        return 503, body
    return 200, body


def create_app() -> FastAPI:
    # Also done by the CLI callback, but repeated here so the guarantee holds however the ASGI app is
    # started -- `uvicorn regthreads.api.app:app`, gunicorn, or a reload worker never touch the CLI, and
    # would otherwise run with the §10 redaction processor absent.
    load_dotenv_into_environ()
    settings = get_settings()
    configure_logging(settings.log_level, json_output=not sys.stderr.isatty())

    app = FastAPI(
        title="RegThreads",
        version=__version__,
        description="Indian fintech regulatory-change monitor (RBI / NPCI / SEBI / BSE).",
    )

    @app.get("/health", tags=["ops"])
    def health() -> JSONResponse:
        status, body = _health()
        return JSONResponse(status_code=status, content=body)

    # §7 UI pages. Imported here so `/health` keeps working if a template is broken at import time.
    from regthreads.api import errors, pages, v1, v1_ops, v1_threads

    errors.install(app)
    app.include_router(v1.router)
    app.include_router(v1_threads.router)
    app.include_router(v1_ops.router)
    app.include_router(v1_ops.feed_router)

    app.mount("/static", StaticFiles(directory=pages.HERE / "static"), name="static")
    app.include_router(pages.router)

    def _error_page(request: Request, status: int, title: str, detail: str) -> Response:
        ctx = pages.shell_context(request) if status < 500 else {}
        ctx.update(status=status, title=title, detail=detail)
        return pages.templates.TemplateResponse(request, "error.html", ctx, status_code=status)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> Response:
        if request.url.path.startswith("/api/"):
            return errors.envelope(exc.status_code, errors.default_code(exc.status_code), str(exc.detail))
        title = "Page not found" if exc.status_code == 404 else "That request did not work"
        detail = "There is nothing at this address." if exc.detail == "Not Found" else str(exc.detail)
        return _error_page(request, exc.status_code, title, detail)

    @app.exception_handler(SQLAlchemyError)
    async def database_error(request: Request, exc: SQLAlchemyError) -> Response:
        # The page shell needs the database too, so this one renders without it.
        log.error("pages.db_error", path=request.url.path, error=str(exc)[:300])
        return _error_page(
            request,
            503,
            "The archive is not reachable",
            "RegThreads could not read its database. Check that the postgres service is running, then reload.",
        )

    return app


app = create_app()
