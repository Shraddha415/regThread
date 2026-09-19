# Decision log — RegThreads

Append-only. Newest entries at the bottom of each phase section. Every entry records **when**, **what**
and **why**. Decisions that contradict `docs/SYSTEM_DESIGN.md` or `docs/BLUEPRINT.md` are not recorded
here — per `CLAUDE.md` they require an ADR in `docs/adr/` instead, and this log then links to it.

Timestamps are `YYYY-MM-DD HH:MM IST` (the project's display timezone, §13.4-10).

Legend for **Kind**:
`setup` environment/tooling · `spec` reading of an ambiguous spec point · `impl` implementation choice ·
`defer` deliberately postponed · `blocked` waiting on the owner · `adr` promoted to an ADR.

---

## Phase 0 — Foundation and source probe

### 2026-09-19 16:20 IST — D-001 · setup · Work directly in `/home/alkris/regThread`, no git worktree

**What.** All Phase 0 work happens in the primary working directory rather than an isolated
`.claude/worktrees/` copy.

**Why.** The directory was a greenfield, non-git folder holding only `CLAUDE.md` and `docs/`. A worktree
requires an existing git repository, and isolating a brand-new project away from the path the owner
chose would leave the deliverable somewhere unexpected. No other job is touching this checkout.

### 2026-09-19 16:20 IST — D-002 · setup · `git init -b main`

**What.** Initialised the repository on branch `main`.

**Why.** §13.1 prescribes `git init` as the first bootstrap step. `main` is the modern default and the
name the CI workflow in §9 will reference. Nothing is ever pushed: the owner's standing instruction is
that pushes and pull requests need explicit per-instance approval, so this repository stays local until
the owner says otherwise.

### 2026-09-19 16:20 IST — D-003 · setup · Commit author name set to "Shraddha Chouksey"

**What.** `git config --global user.name "Shraddha Chouksey"`. The previous values were saved so the
change can be undone exactly:

```
ORIG_GIT_USER_NAME=Wasim Shaikh
ORIG_GIT_USER_EMAIL=wasim.shaikh@lexxpluss.com
```

Revert at the end of the project with:

```bash
git config --global user.name "Wasim Shaikh"
```

**Why.** Requested by the owner on 2026-09-19. Only the *name* was changed; `user.email` is still
`wasim.shaikh@lexxpluss.com` because no address was given for Shraddha Chouksey. Commits are local and
unpushed, so the address can be corrected and history rewritten cheaply if a different one is wanted.
**Open question for the owner — see `BLOCKED-1`.**

### 2026-09-19 16:20 IST — D-004 · setup · No `Co-Authored-By` or tool-attribution trailers on commits

**What.** Commit messages carry the `P<phase> §<section>: <what>` subject and nothing else — no
`Co-Authored-By`, no "Generated with" line.

**Why.** The owner's global instructions require the git-configured author to be the sole contributor on
every commit, and state that this overrides any harness convention that appends such trailers.

### 2026-09-19 16:20 IST — D-005 · setup · Python 3.12.13 supplied by uv, not the system interpreter

**What.** The project pins `requires-python = ">=3.12"` and uv resolves it to its own managed
CPython 3.12.13 (already present at `~/.local/share/uv/python/cpython-3.12-linux-x86_64-gnu`).

**Why.** The host is Ubuntu 26.04 whose system interpreter is Python 3.14.4; §1 of the blueprint
specifies Python 3.12 and the Docker image is `python:3.12-slim`. Using uv's 3.12 keeps local runs and
container runs on the same minor version, which matters because several dependencies (PyMuPDF,
fastembed/ONNX) ship compiled wheels per Python version.

### 2026-09-19 16:20 IST — D-006 · defer · `tesseract` not installed locally in Phase 0

**What.** OCR is not installed on the host yet. The Docker image installs `tesseract-ocr` and
`tesseract-ocr-eng` per §1.1.

**Why.** Installing it needs `sudo`, which requires the owner's password, and nothing in Phase 0 calls
OCR — `parse/ocr.py` first appears in Phase 2. Deferring avoids blocking the build on an interactive
prompt. **Owner action recorded as `BLOCKED-6`.**

### 2026-09-19 16:35 IST — D-007 · impl · `google-cloud-aiplatform` left out of the dependency list

**What.** §1.1 lists `google-cloud-aiplatform>=1.70` with the note *"VERIFY: some LiteLLM versions import
google.cloud.aiplatform for vertex_ai; drop if not needed"*. It is **not** installed. Only
`google-auth>=2.30` is.

**Why.** It is a very large dependency tree and the spec itself marks it as conditional. The VERIFY
method is `regthreads llm probe`: if the probe fails with an import error from LiteLLM's Vertex route,
the package is added and this entry is superseded. Installing it speculatively would contradict
§13.4-11 (VERIFY items are resolved by the probe, not by assumption).

### 2026-09-19 16:35 IST — D-008 · setup · `.python-version` pins 3.12

**What.** `requires-python = ">=3.12"` let uv resolve Python **3.13.14**. Added a `.python-version` file
containing `3.12`, deleted `.venv` and re-synced; the environment is now 3.12.13.

**Why.** The container is `python:3.12-slim` (§9). A local interpreter one minor version ahead of the
image means different compiled wheels for PyMuPDF and fastembed/ONNX, so a bug can appear in one place
and not the other. The floor stays `>=3.12` (that is what the blueprint specifies); the pin only governs
this working copy and CI.

### 2026-09-19 16:35 IST — D-009 · impl · Lint/type/test configuration choices not specified by the blueprint

**What.** ruff `line-length = 120`, rule set `E,F,I,UP,B,C4,SIM,RUF`, ignoring `B008` and `RUF012`;
`E501` additionally ignored under `alembic/versions/` and `tests/`. mypy is strict on definitions
(`disallow_untyped_defs`, `disallow_incomplete_defs`, `warn_return_any`) but not `strict = true`.
pytest declares the `live` and `integration` markers with `--strict-markers`.

**Why.** The blueprint prescribes the tools but no settings. 120 columns suits a codebase full of regex
grammars and reference-number literals. `B008` must be off because it fires on the standard FastAPI
`Depends()` and Typer `typer.Option()` idioms. `E501` is relaxed in `alembic/versions/` because §13.3
requires the §3 DDL to be reproduced **verbatim**, and reflowing it would break that guarantee. Full
`strict = true` was rejected because SQLAlchemy 2.0 mapped classes and the untyped third-party packages
(litellm, feedparser, trafilatura, fastembed) would force blanket `# type: ignore` comments that hide
real errors; `--strict-markers` turns a typo in `-m live` into an error instead of a silent no-op
(§13.4-9 depends on that marker working).

### 2026-09-19 16:35 IST — D-010 · spec · `fitz` import name is deprecated in the installed PyMuPDF

**What.** PyMuPDF 1.28.2 warns: *"The `fitz` API is deprecated and will be removed in future. Use
`import pymupdf` instead."* §1 and §9 of the docs refer to PyMuPDF as `fitz`. `parse/pdf.py` (Phase 2)
will `import pymupdf`.

**Why.** Naming only; no design change, so no ADR. Recorded so Phase 2 does not copy the `fitz` spelling
out of the documents and inherit a deprecation warning that `filterwarnings = ["error::..."]` would
later turn into a test failure.
