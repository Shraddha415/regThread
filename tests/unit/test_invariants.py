"""Invariants from §13.4 that can be checked mechanically against the source tree.

These are the rules `CLAUDE.md` says to stop and write an ADR rather than break. A grep in a code review
catches them only when someone remembers to grep.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "src" / "regthreads"

#: §13.4-7, as corrected against §5.6 — `batch.py` arrives in Phase 5.
LITELLM_ALLOWED = {"extract/llm/client.py", "extract/llm/caps.py", "extract/llm/batch.py"}

#: Provider SDKs. LiteLLM depends on some of these itself; *our* code may not import them.
PROVIDER_SDK_ROOTS = {"litellm", "anthropic", "openai", "vertexai", "google"}

#: §13.4-1. `db/engine.py` creates the engine; `db/repo/*` holds every query. Alembic is migrations,
#: which are DDL by definition and live outside `src/`.
SQL_ALLOWED_PREFIXES = ("db/repo/", "db/engine.py", "db/models.py")


def python_files() -> list[Path]:
    return sorted(p for p in SRC.rglob("*.py") if "__pycache__" not in p.parts)


def relative(path: Path) -> str:
    return str(path.relative_to(SRC))


def imported_roots(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            roots.add(node.module.split(".")[0])
    return roots


@pytest.mark.parametrize("path", python_files(), ids=relative)
def test_no_provider_sdk_outside_the_llm_client(path: Path) -> None:
    """§13.4-7: only `extract/llm/{client,caps,batch}.py` may import litellm or a provider SDK.

    This is what makes A-6 true — the provider is a `.env` choice, not a dependency of the codebase.
    """
    offenders = imported_roots(path) & PROVIDER_SDK_ROOTS
    if relative(path) in LITELLM_ALLOWED:
        return
    assert not offenders, f"{relative(path)} imports {sorted(offenders)}; §13.4-7 forbids it here"


@pytest.mark.parametrize("path", python_files(), ids=relative)
def test_only_settings_reads_the_environment(path: Path) -> None:
    """§13.3 item 1: nothing but settings.py reads `os.environ`.

    `settings.py` itself is exempt, and so is its `load_dotenv_into_environ()` helper, which *writes*
    the environment for LiteLLM without reading any value (decision.md D-012).
    """
    if relative(path) == "settings.py":
        return
    source = path.read_text(encoding="utf-8")
    for needle in ("os.environ", "os.getenv", "getenv("):
        assert needle not in source, f"{relative(path)} touches the environment directly ({needle})"


@pytest.mark.parametrize("path", python_files(), ids=relative)
def test_google_credentials_are_never_read_by_application_code(path: Path) -> None:
    """§5.6 / §13.4-7: LiteLLM reads the service-account path; we never open or pass it."""
    source = path.read_text(encoding="utf-8")
    if relative(path) in {"settings.py", "extract/llm/client.py", "extract/llm/caps.py"}:
        # These may *name* the variable in a docstring explaining that they do not use it.
        code = "\n".join(
            line for line in source.splitlines() if not line.strip().startswith(("#", '"', "*"))
        )
        assert "GOOGLE_APPLICATION_CREDENTIALS" not in code or "load_dotenv" in code
        return
    assert "GOOGLE_APPLICATION_CREDENTIALS" not in source, f"{relative(path)} references the key path"


@pytest.mark.parametrize("path", python_files(), ids=relative)
def test_no_vertex_parameters_are_passed_to_completion(path: Path) -> None:
    """§5.6: `vertex_project` / `vertex_location` / `vertex_credentials` come from the environment."""
    source = path.read_text(encoding="utf-8")
    code = "\n".join(line for line in source.splitlines() if not line.strip().startswith("#"))
    for parameter in ("vertex_project=", "vertex_location=", "vertex_credentials="):
        assert parameter not in code, f"{relative(path)} passes {parameter} explicitly"


@pytest.mark.parametrize("path", python_files(), ids=relative)
def test_raw_sql_stays_in_the_repo_layer(path: Path) -> None:
    """§13.4-1: services and adapters never build SQL.

    `api/app.py` is the one caller outside `db/repo/` that issues `select 1` as a liveness ping; it is
    listed here rather than silently tolerated.
    """
    name = relative(path)
    if name.startswith(SQL_ALLOWED_PREFIXES) or name == "api/app.py":
        return
    source = path.read_text(encoding="utf-8")
    assert "sqlalchemy import text" not in source, f"{name} imports sqlalchemy.text outside db/repo"
    assert "from sqlalchemy import select" not in source, f"{name} builds a query outside db/repo"


def test_the_allowlist_itself_still_matches_the_tree() -> None:
    """A file renamed out from under the allowlist would make these tests vacuously pass."""
    existing = {relative(p) for p in python_files()}
    assert "extract/llm/client.py" in existing
    assert "extract/llm/caps.py" in existing
    assert {"db/repo/sources.py", "db/repo/companies.py", "db/repo/entity_types.py"} <= existing


# --------------------------------------------------------------------------- Phase 1 additions
def test_only_parse_pdf_opens_a_pdf() -> None:
    """Owner's rule: PDF text extraction lives only in `parse/pdf.py`, and uses `import pymupdf` (not `fitz`)."""
    for path in python_files():
        roots = imported_roots(path)
        if relative(path) == "parse/pdf.py":
            assert "pymupdf" in roots and "fitz" not in roots
        else:
            assert not roots & {"pymupdf", "fitz"}, f"{relative(path)} imports a PDF library"


def test_adapters_do_no_io_of_their_own() -> None:
    """§13.4-2: adapters reach the network only through the PoliteClient they are handed, and never the DB,
    a PDF or the LLM."""
    forbidden = {"sqlalchemy", "httpx", "requests", "urllib3", "pymupdf", "fitz", "litellm", "socket"}
    adapters = [p for p in python_files() if relative(p).startswith("fetch/adapters/")]
    assert {relative(p) for p in adapters} >= {"fetch/adapters/rbi.py", "fetch/adapters/sebi.py"}
    for path in adapters:
        assert not imported_roots(path) & forbidden, relative(path)
        source = path.read_text(encoding="utf-8")
        # the enums in `db.models` are vocabulary, not database access; the repo layer and the engine are
        assert "regthreads.db.repo" not in source and "regthreads.db.engine" not in source, relative(path)
        assert "open(" not in source and "Session" not in source, relative(path)


def test_only_the_parse_runner_deletes_spooled_bytes() -> None:
    """§13.4-5 is enforced in `parse/runner.py`; nothing else may remove (or decide to keep) a body."""
    callers = [relative(p) for p in python_files() if "storage.delete" in p.read_text(encoding="utf-8")]
    assert callers == ["parse/runner.py"]


def test_identity_fields_are_written_only_by_rules_and_the_driver() -> None:
    """§13.4-4: `reference_number`, `reference_aliases`, `dedup_key` and `content_hash` are assigned by the rules
    runner and the fetch driver (and the repo functions they call) - never by the API, the LLM or the UI."""
    fields = {"reference_number", "reference_aliases", "dedup_key", "content_hash"}
    writers = {"extract/rules/runner.py", "fetch/base.py", "fetch/driver.py"}
    for path in python_files():
        if relative(path) in writers or relative(path).startswith("db/"):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                targets = [t.attr for t in node.targets if isinstance(t, ast.Attribute)]
                assert not fields & set(targets), f"{relative(path)} assigns an identity field (§13.4-4)"
            if isinstance(node, ast.Call):
                callee = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
                if callee in {"Event", "values", "update"}:
                    assert not fields & {k.arg for k in node.keywords if k.arg}, (
                        f"{relative(path)} writes an identity field (§13.4-4)"
                    )
