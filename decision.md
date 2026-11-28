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

### 2026-09-19 16:55 IST — D-011 · impl · Operationally required settings default to empty and are enforced at point of use

**What.** §9 describes `settings.py` as *"validates env at import"*. `CONTACT_EMAIL`, `API_KEY` and
`LLM_MODEL` are nevertheless declared with empty defaults. Each has a `require_*()` accessor that raises
`ConfigError` with an actionable message at the moment the value is actually needed — `PoliteClient`
construction, the write-endpoint dependency, and the LLM client respectively.

**Why.** Hard-required fields would make `regthreads --help`, `ruff`, `mypy` and the entire unit suite
fail in a bare checkout, and would make Phase 0 impossible: `LLM_MODEL` *cannot* be known before
`llm probe` resolves Appendix A V12/V16, which is itself a Phase 0 task. Deferring the check to the
boundary keeps the fail-fast behaviour where it matters (no source is ever fetched without a contact
address) without making an unconfigured checkout unusable. Type-level validators — the provider prefix,
the Vertex project/region pair, budget floors, price-override pairing — still run eagerly at
construction, which is what §13.3 actually enumerates.

### 2026-09-19 16:55 IST — D-012 · impl · `GOOGLE_APPLICATION_CREDENTIALS` is not a `Settings` field; `load_dotenv_into_environ()` bridges host runs

**What.** `Settings` declares `VERTEXAI_PROJECT` and `VERTEXAI_LOCATION` (presence-checked only, never
read back) but deliberately has **no** `google_application_credentials` field. A separate helper,
`settings.load_dotenv_into_environ()`, copies `.env` into `os.environ` without inspecting any value, and
is called once from each entrypoint (CLI, API, scheduler).

**Why.** §5.6 and §13.4-7: LiteLLM authenticates by reading those variables from the **process
environment** itself, and application code must never touch them. Inside Compose that happens through
`env_file:`. On the host, however, pydantic-settings parses `.env` into the `Settings` *object* and never
exports anything, so `uv run regthreads llm probe` would run with no Vertex credentials visible to
LiteLLM and fail with a confusing auth error. The helper closes that gap using `python-dotenv`, which is
already a pydantic-settings dependency, so no package is added. It is a bootstrap step, not credential
handling: existing environment variables always win, and the function never looks at a value.
The alternative — telling the owner to remember `uv run --env-file .env …` — was rejected because it
fails silently and contradicts the command list in `CLAUDE.md`.

### 2026-09-19 16:55 IST — D-013 · spec · `.env.example` ships `LLM_MODEL` and `VERTEXAI_LOCATION` **blank**

**What.** §13.2's template contains `LLM_MODEL=vertex_ai/claude-haiku-4-5@20251001` and
`VERTEXAI_LOCATION=us-east5`, both annotated VERIFY. The shipped `.env.example` leaves both empty and
explains in a comment how to resolve them.

**Why.** §13.4-11: *"A URL, selector or field name marked VERIFY is not hardcoded until `probe` has
recorded a PASS in `docs/source-notes.md`."* A template value is hardcoding by another name — the owner
copies the file and inherits the guess. A model id that is not enabled in this project's Model Garden,
or is not served in that region, fails at the first real call with an opaque 404. Empty plus a pointer to
`regthreads llm probe --model <candidate>` cannot silently be wrong.

### 2026-09-19 16:55 IST — D-014 · impl · `.env.example` defaults `DATABASE_URL` to `localhost`, Compose overrides it

**What.** §13.2 ships the container URL (`@postgres:5432`) active with the host URL commented out. That
is inverted here: the template is `@localhost:5432`, and `docker-compose.yml` sets `DATABASE_URL`
explicitly in the `api` and `scheduler` service environments.

**Why.** `.env` is read by the **host** CLI, and §13.1's own bootstrap sequence runs
`uv run regthreads db upgrade`, `sources sync`, `sources probe` and `llm probe` from the host. With the
container URL active, every one of those commands fails to resolve the hostname `postgres`. Putting the
container value where it belongs — in the Compose service definition — makes both paths correct without
the owner editing a line back and forth.

### 2026-09-19 16:55 IST — D-015 · impl · Every comment in `.env.example` is on its own line

**What.** No trailing `# …` comments after a variable assignment.

**Why.** Found by actually parsing the file: python-dotenv treats everything after `KEY=` as the value,
so `CONTACT_EMAIL=                # OWNER — ...` yields the comment text as the email address. The first
draft failed `Settings` validation on five fields for exactly this reason. A test
(`test_env_example_parses_as_shipped`) now loads the shipped template through `Settings` so the file can
never rot into something that does not parse.

### 2026-09-19 20:30 IST — D-016 · spec · Specification audit run before implementation; findings recorded in `docs/spec-findings.md`

**What.** Ten independent readers audited `docs/BLUEPRINT.md` and `docs/SYSTEM_DESIGN.md` — one per
dimension (the §3 DDL as executable SQL, the §5.6 LLM layer against the *installed* LiteLLM, Phase-0
executability, the §13.4 invariants, adapters and YAML, extraction rules, linking/threads,
API/digest/health, the dependency stack, scope/sequencing) — and every claim was then handed to a
separate adversarial verifier instructed to refute it. **89 findings survived** (7 CONFIRMED,
82 PARTIAL); 17 were rejected as non-defects; 43 verifications could not complete and are listed
unverified in Appendix B of that file.

**Why.** `CLAUDE.md` requires the design to be implemented *as written* and the §13.4 invariants not to
be broken, so a contradiction inside the specification is not something to discover in Phase 3 — it is
something to find before the first table is created. Auditing with independent readers and an
adversarial verification pass keeps the list honest: a "contradiction" that dissolves on reading 30
lines of context is worse than useless, because it invites a change to a document that was already
right. Nothing in `docs/spec-findings.md` changes the specification; it is the input to `decision.md`
entries and, where a design decision genuinely moves, to an ADR.

### 2026-09-19 20:30 IST — D-017 · impl · Postgres publishes on `127.0.0.1:5432` only

**What.** `docker-compose.yml` maps `"127.0.0.1:5432:5432"`. §9's compose description lists no ports at
all, and §10 checks off *"port not published outside the Compose network"*.

**Why.** Resolves finding F01/F04 (CONFIRMED). §13.1's own bootstrap runs `db upgrade`, `sources sync`,
`sources probe --all` and `pytest -q` **from the host**, and §13.5 wants a transactional test database —
none of which can reach a port that is not published. Binding to the loopback interface satisfies what
§10 is actually protecting against ("no remote access"): the port is unreachable from anything but this
machine. The alternative, running every CLI command inside a container, contradicts the command list in
`CLAUDE.md` and makes the edit-run loop painful.

### 2026-09-19 20:30 IST — D-018 · impl · `.env` is optional to Compose, and `secrets/` is mounted as a directory

**What.** Both service definitions use the long `env_file:` form with `required: false`.
`docker-compose.yml` mounts `./secrets:/run/secrets:ro` — the whole directory — rather than §9's
`./secrets/gcp-sa.json:/run/secrets/gcp-sa.json:ro`.

**Why.** Two footguns, both hit in practice. `docker compose config` fails outright in a fresh checkout
if `.env` is declared and missing, which breaks CI validation and the first `docker compose up`. And
bind-mounting a *file* that does not exist yet makes Docker silently create a **directory** at the
source path, after which LiteLLM reports that the credentials path is not a file — a confusing failure
for the exact step (`llm probe`) that is already the most likely to fail. Mounting the directory makes a
missing key behave like a missing key. `secrets/README.md` records this.

### 2026-09-19 20:30 IST — D-019 · impl · Image pins `uv` by tag and installs dependencies in a separate layer

**What.** `Dockerfile` copies uv from `ghcr.io/astral-sh/uv:0.11.23`, runs `uv sync --frozen --no-dev
--no-install-project` before the source is copied, then `uv sync --frozen --no-dev` after.

**Why.** `--frozen` makes the image fail loudly if `uv.lock` and `pyproject.toml` have drifted, rather
than silently resolving something different from what was tested. Splitting the dependency install from
the project install means a source edit rebuilds one small layer instead of re-downloading PyMuPDF,
fastembed and LiteLLM. Pinning uv by tag keeps the builder itself reproducible. `--no-dev` keeps pytest,
ruff and mypy out of the runtime image.

### 2026-09-19 20:50 IST — D-020 · impl · The §3 DDL is extracted from the document, not retyped

**What.** `alembic/versions/0001_initial.py` holds the §3.1 and §3.2 fenced SQL blocks byte-for-byte, as
two raw string constants. They were extracted programmatically from `docs/SYSTEM_DESIGN.md`, not
transcribed.

**Why.** §13.3 item 2 says the migration is *"the §3 DDL as `op.execute()` blocks"* and §13.4 makes §3
the source of truth. A hand-retyped copy of 360 lines of DDL introduces exactly the class of error that
is most expensive to find later — a dropped index, a `text` where the document says `text[]`, an enum
label out of order — and it silently becomes a second, competing source of truth. Extracting it means a
diff between this file and §3 is empty by construction. Verified against PostgreSQL 16.15 with
pgvector 0.8.6: 21 tables, 15 enum types, 59 indexes, and `events.search_tsv` accepted as a STORED
generated column, with `downgrade base` → `upgrade head` producing an identical schema and a second
`upgrade` changing nothing (§13.4-8).

### 2026-09-19 20:50 IST — D-021 · impl · The migration runs DDL through `exec_driver_sql`, not `op.execute`

**What.** A small `_run()` helper calls `op.get_bind().exec_driver_sql(sql)`.

**Why.** Found by running it. `op.execute()` passes a string through `sqlalchemy.text()`, which treats
`:name` as a bind parameter — **including inside SQL comments**. §3.2's `effective_dates` column carries
the comment `-- [{"date":"2027-04-01","scope":"...","is_deadline":false}]`, so `:false` is read as a
parameter and the migration dies with *"A value is required for bind parameter 'false'"*. The
alternatives were to escape the colons (`\:false`) or delete the comments, both of which break the
byte-for-byte guarantee that is the whole point of D-020. Going through the driver skips bind parsing
entirely and leaves the text untouched.

### 2026-09-19 20:50 IST — D-022 · impl · The schema test parses §3 out of the design document

**What.** `tests/integration/test_schema_matches_spec.py` extracts the §3 SQL blocks from
`docs/SYSTEM_DESIGN.md` at test time and compares the parsed tables, enum types (name *and* ordered
label list), and index names against `pg_catalog` / `information_schema`.

**Why.** A test that hardcodes the expected object list is a third copy of the schema, and the one most
likely to be updated last. Parsing the document means the test fails whichever of the three moved — the
document, the migration, or the database. It also enforces the direction of authority: if §3 changes,
the test fails until the migration follows, which is the rule §13.3 states.

### 2026-09-19 20:50 IST — D-023 · impl · Alembic takes its URL from `settings`, and `--autogenerate` is not used

**What.** `alembic.ini` contains no `sqlalchemy.url`; `alembic/env.py` sets it from
`get_settings().database_url` (escaping `%` for configparser). `target_metadata` is wired to
`db.models.Base` behind a `try/except ImportError` so migrations work before `models.py` exists.

**Why.** §13.3 item 1: `settings.py` is the only module that reads the environment, so a second copy of
the DSN in a checked-in ini file would both duplicate it and risk committing a password. Autogenerate is
deliberately unused because the DDL — not the ORM — is the source of truth (§13.3 item 2); wiring
`target_metadata` anyway means `alembic check` can still report drift, which is useful as a warning
without being the mechanism.

### 2026-09-19 20:50 IST — D-024 · impl · Integration tests skip, rather than fail, when PostgreSQL is absent

**What.** The `db_engine` fixture in `tests/conftest.py` tries one `SELECT 1` and calls `pytest.skip`
if the connection fails.

**Why.** `CLAUDE.md` requires `uv run pytest -q` before any task is declared done, and a hard failure
when the database container happens to be down turns that gate into noise that gets ignored. CI always
has PostgreSQL (the `services:` block), so the tests are still enforced where enforcement matters. Unit
tests are unaffected — they never open a connection at all (§13.4-9).

### 2026-09-19 21:15 IST — D-025 · impl · ORM enums declare `create_type=False` and `values_callable`

**What.** `db/models.py` binds each Python `StrEnum` to its PostgreSQL type through a helper that passes
`create_type=False` and `values_callable=lambda e: [m.value for m in e]`.

**Why.** `create_type=False` keeps the migration the sole creator of the enum types — without it,
anything that touches the metadata could try to `CREATE TYPE` and collide. `values_callable` is not
optional: SQLAlchemy sends enum **member names** by default, so `SourceType.REGULATOR` would be written
as `'REGULATOR'` against a type whose labels are lowercase, and every insert would fail on a value that
looks correct in Python. A test asserts the Python members equal the `pg_enum` labels in order.

### 2026-09-19 21:15 IST — D-026 · impl · `search_tsv` is mapped as a `Computed` column, and `text` is imported as `sql`

**What.** `Event.search_tsv` uses `Computed(<the §3 expression>, persisted=True)`. The
`sqlalchemy.text` function is imported as `sql`.

**Why.** Declaring the generated column plainly would make the ORM include it in every INSERT, which
PostgreSQL rejects; `Computed` marks it read-only while still allowing `Event.search_tsv` in queries.
The expression is the one place §3 is deliberately duplicated, and the integration test checks the live
`generation_expression`, so the copy cannot rot silently. The `sql` alias exists because
`RawDocument.text` is a real column name from §3, and inside a class body a `text:` attribute shadows
the imported `text()` function — mypy caught it as *"Mapped[str | None] not callable"* on the next two
`server_default` arguments.

### 2026-09-19 21:15 IST — D-027 · impl · `real` columns map to `postgresql.REAL`

**What.** Confidence columns use `sqlalchemy.dialects.postgresql.REAL`, not `sqlalchemy.Real`
(which does not exist) or `Float`.

**Why.** §3 specifies `real` — 4-byte single precision. `Float` would map to `double precision` and
report a type mismatch against the live schema. Confidences are 0–1 with two significant digits; single
precision is what the document asked for and what the database has.

### 2026-09-19 21:40 IST — D-028 · spec · `/health` treats a never-run pipeline as healthy, and `pipeline.tick` names the key

**What.** `GET /health` returns `200 {"status":"ok","db":"ok","last_pipeline_tick": null}` when no
pipeline tick has ever run, `503` when the database is unreachable, and `503 {"status":"stale", …}` when
a tick exists and is older than 60 minutes. The `pipeline_state` key is `pipeline.tick`, declared as a
constant in `db/repo/pipeline_state.py`.

**Why.** Resolves findings F02, F03 and F27. §7 specifies *"503 when DB unreachable or last tick > 60
min ago"* but never says what happens before the first tick, and §2.2 names only `link.watermark` and
`embed.watermark`, so nothing said where `last_pipeline_tick` comes from. On a fresh install the
scheduler has no jobs (they are Phase 1), so a literal reading makes Phase 0's own Definition of Done —
*"`docker compose up` → /health 200"* — unreachable. A never-run pipeline is a different state from a
stalled one, so it is reported as healthy with a `null` timestamp. The `/health` vs `/health/ready`
split that finding F03 suggested was **not** adopted: its own verifier judged that a §7 redesign was not
justified by the evidence, and one endpoint matching §7 is the smaller change.
**Verified:** `docker compose up` → `curl localhost:8000/health` → `200
{"status":"ok","db":"ok","last_pipeline_tick":null}`.

### 2026-09-19 21:40 IST — D-029 · setup · The image installs uv from PyPI instead of copying it from ghcr.io

**What.** `Dockerfile` runs `pip install --no-cache-dir "uv==${UV_VERSION}"` with
`ARG UV_VERSION=0.11.23`, replacing `COPY --from=ghcr.io/astral-sh/uv:0.11.23`.

**Why.** Forced, not preferred. `docker pull ghcr.io/astral-sh/uv:0.11.23` fails on this machine with
*"error from registry: denied"* — the token endpoint answers 200 but the pull is refused, so a registry
policy blocks ghcr.io here while Docker Hub works. Installing from PyPI keeps the version pinned and
costs one pip layer. If ghcr becomes reachable, the `COPY --from` form is slightly leaner and can be
restored.

### 2026-09-19 21:40 IST — D-030 · impl · The scheduler process starts with zero jobs in Phase 0

**What.** `scheduler.py` builds a `BlockingScheduler` with `timezone=settings.tz` and job defaults
`coalesce=True`, `max_instances=1`, `misfire_grace_time=300`, and registers no jobs.

**Why.** `docker-compose.yml` runs a `scheduler` service from Phase 0, and §12 does not create
`scheduler.py` until Phase 1 (finding F02). Rather than leave the service pointing at a module that does
not exist, it starts empty: that proves the container, settings, timezone and database wiring before any
job depends on them, and Phase 1 adds §2.4's jobs to an already-working process. `coalesce=True` matters
before the first job exists because it is the behaviour that stops a restart after downtime from firing
every missed run at once. **Verified:** the container logs
`scheduler.starting jobs=0 timezone=Asia/Kolkata`.

### 2026-09-19 21:40 IST — D-031 · defer · Starlette's `TestClient` deprecation warning is left alone

**What.** The suite emits *"Using `httpx` with `starlette.testclient` is deprecated; install `httpx2`
instead."* No change made.

**Why.** §1.1 specifies `httpx[http2]`, and the application itself uses httpx for every outbound fetch
through `PoliteClient`. Adding `httpx2` to satisfy a test-only deprecation would mean two HTTP client
libraries in the lockfile for no behavioural gain. Recorded so it is a known warning rather than a
mystery; revisit if Starlette actually drops httpx support.

### 2026-09-19 22:10 IST — D-032 · spec · The `defaults:` block is not reproduced in `config/sources.yaml`

**What.** §4.4's sample opens with `defaults: {user_agent, domain_min_interval_s, request_timeout_s}`.
The shipped file omits it; a comment at the top of the file records why. `PoliteClient` owns the
User-Agent, the 30 s timeout and the 5 s default spacing, all from `settings.py`. Per-source overrides
(Reddit's 2 s) stay in each source's `config` jsonb, exactly as §4.4 already has them.

**Why.** Resolves finding F11. None of the three keys maps to a column of the `sources` table (§3.2), no
merge rule is specified anywhere, and all three values are already stated normatively in §4.2 — so the
block is orphaned config with three plausible and mutually incompatible implementations. The concrete
hazard is the User-Agent: its value contains two un-interpolated placeholder tokens with no substitution
rule defined in either document, so an implementer who reads §4.4 and not §4.2 ships a literal
placeholder as the contact address to every regulator — on sites §4.3 explicitly warns will 403 an
aggressive client. One owner for the value, in the module that sends the header.

### 2026-09-19 22:10 IST — D-033 · impl · Every source with an unresolved VERIFY row ships `enabled: false`

**What.** `bse_announcements` and `npci_netc` are added with `enabled: false`, joining `npci_bbps`,
`editorial_moneycontrol` and `editorial_et`, which §4.4 already ships disabled. A test asserts it, and a
second test asserts no *enabled* source still has a `REPLACE_WITH…` placeholder URL.

**Why.** Findings F09, F16 and F25. `npci_netc` is fully specified in §4.3 ("enabled: false in v1") but
missing from the §4.4 sample; copying it in is the editorial fix. `bse_announcements` had no `enabled:`
key at all, so the §3.2 default (`true`) would apply and `sources probe --all` — a Phase 0 Definition of
Done item — would hit `api.bseindia.com` **before** anyone has read the Terms of Use. That inverts A-4's
own fail-safe ("if automated retrieval is disallowed, set `enabled: false`") and makes a legal decision
by accident. Off is the only defensible default until the owner rules.

### 2026-09-19 22:10 IST — D-034 · impl · `groww` and `pinelabs` ship with no scrip code and disabled

**What.** §4.5 gives both `bse_scrip_code: "VERIFY"`. The shipped watchlist omits the field for both and
sets `enabled: false`. `CompanyConfig` rejects any `bse_scrip_code` that is not all digits.

**Why.** Appendix A V9. A VERIFY marker is not a value: `strScrip=VERIFY` would go out as a query
parameter to the BSE endpoint. The validator turns the whole class of mistake — a placeholder, a typo, a
stray space — into a startup error rather than a malformed request, and the two companies stay out of
the query loop until the codes are read off bseindia.com.

### 2026-09-19 22:10 IST — D-035 · impl · Registry models are `extra="forbid"` and cross-validated as a bundle

**What.** Every config model forbids unknown keys, and `ConfigBundle` additionally checks: entity-type
`parent_code` resolves and the parent graph is acyclic; every code referenced from `regulated_as`, from
a source's `default_applies_to`, and from `keywords.applies_to_hints` exists in the vocabulary; source,
company and entity keys are unique; editorial and community sources are never `is_fact_source` and never
`retention: full`; entity aliases are lowercase.

**Why.** §1 promises config that "fails fast on misconfiguration", and each of these is a failure that is
otherwise silent rather than loud. A typo'd YAML key configures nothing and looks fine. An unknown
`applies_to` code produces an event that no filter ever matches. §4.7 makes `parent_code` a *semantic
implication* walked at query time, so a cycle hangs a request instead of raising — the acyclicity check
is the one finding F10 recommended that can be implemented without touching the vocabulary itself. A
lowercase-alias rule matters because §4.6's matching is done on lowercased text, so a capital letter in
an alias means that alias can never fire. Running the loader over the shipped registries found no
violations: all 51 entity codes resolve and every reference into them is valid.

### 2026-09-19 22:35 IST — D-036 · impl · `sources sync` is upsert-by-key and never deletes

**What.** `sync_to_db()` upserts `entity_types`, then `companies`, then `sources`, keyed on the natural
key of each. A row present in the database but absent from the YAML is left alone. `enabled` is owned by
the YAML; a source is retired by setting `enabled: false`, not by deleting its entry.

**Why.** Finding F09: §4.4 calls the file *"every source the system knows about"* and §12 says sync
*"upserts these into the DB"*, but nothing states what happens to a row the file no longer mentions.
Deleting would break the foreign keys in `fetch_runs`, `raw_documents`, `events` and `alerts` — the
history of a source outlives the decision to stop polling it. Two columns are deliberately excluded
from the update set for the same reason: `sources.robots_allowed` and `companies.newsroom_feed_url` are
both *discovered at runtime* (§4.2 and §4.3's `discover-newsrooms` respectively) and are not in the
YAML, so syncing them would wipe the discovered value on every startup. Entity types go first because
the other two files reference their codes.

### 2026-09-19 22:35 IST — D-037 · impl · Entity types are upserted in two passes

**What.** `entity_types.upsert_many` inserts every row with `parent_code` NULL, then sets the parents in
a second statement.

**Why.** `entity_types.parent_code` is a self-referencing foreign key, so a child inserted before its
parent violates it. The alternative — topologically sorting the YAML — would make the *file's ordering*
load-bearing, so a maintainer who moves a line breaks the sync. Two passes make order irrelevant.
`config_loader` has already proved the graph resolves and is acyclic before any row is written.

### 2026-09-19 22:35 IST — D-038 · impl · Inserted-versus-updated is counted with `xmax = 0`

**What.** Each upsert returns `literal_column("xmax = 0", Boolean)` and counts the true values.

**Why.** The idempotency requirement (§13.4-8) is *"running it twice creates no new rows"*, which needs
a real inserted-versus-updated split, not a row total. `xmax` is 0 on a freshly inserted tuple and the
locking transaction id when `ON CONFLICT` turned the insert into an update, so one `RETURNING` gives the
answer without a second query. The first draft compared `created_at` to `updated_at` instead; that is a
heuristic that breaks the moment a row is updated within the same clock tick it was created. Verified:
first sync reports `21+/0~`, second reports `0+/21~`.

### 2026-09-19 22:35 IST — D-039 · impl · Repo modules import config types under `TYPE_CHECKING`

**What.** `db/repo/{sources,companies,entity_types}.py` import `SourceConfig` / `CompanyConfig` /
`EntityTypeConfig` inside an `if TYPE_CHECKING:` block.

**Why.** §9 puts `sync_to_db()` in `config_loader.py`, so `config_loader` imports the repo modules —
and the repo modules need the config classes for their signatures. That is a circular import, and it
failed at runtime on the first `sources sync`. The repo modules use those names *only* as annotations,
and `from __future__ import annotations` makes annotations strings, so a `TYPE_CHECKING` import keeps
full type checking with no runtime cycle. The alternative, moving `sync_to_db()` out of
`config_loader.py`, would contradict §9.

### 2026-09-19 22:35 IST — D-040 · impl · Registry tests wipe through the test's own session

**What.** `tests/integration/test_sources_sync.py` truncates the three registry tables at the start and
end of each test **using the session under test**, not a second connection.

**Why.** Found by a 120-second hang. pytest tears fixtures down in reverse creation order, so a
`clean_registry` fixture created after the `session` fixture had its teardown run *first* — issuing
`TRUNCATE` on a separate connection while the session still held row locks, which blocked until the run
was killed. Using one connection for both makes the ordering irrelevant. Truncating at all is only safe
because Phase 0 has no `events` / `raw_documents` / `fetch_runs` rows referencing these tables; the
docstring says so, because a later phase will need a different strategy.

### 2026-09-19 23:05 IST — D-041 · impl · Conditional-GET validators are per-call arguments, not client state

**What.** `PoliteClient.get()` takes optional `etag=` and `last_modified=`. The client never remembers
or reuses a validator; the caller decides which requests are conditional.

**Why.** Finding F06. §4.2 reads as a blanket policy — *"send If-None-Match/If-Modified-Since from the
previous `fetch_runs` row"* — but `fetch_runs` holds exactly **one** `etag` per run, while a single run
of `rbi_notifications` issues one feed GET plus N landing pages plus N PDFs. Taken literally, the client
would send the feed's ETag on a PDF request, or the last document's ETag on the next run's feed request,
get a spurious 304, mark the run `skipped`, and silently miss new circulars — the exact failure this
system exists to prevent. Making it an argument means the driver sends validators on the listing request
and not on document downloads, which is what §4.1 already implies. Three tests cover it, including one
asserting that a plain `get()` sends neither header.

### 2026-09-19 23:05 IST — D-042 · impl · The circuit breaker lives in `PoliteClient` but persists through the driver

**What.** `PoliteClient` counts consecutive failures per `source_key` in memory, opens the breaker at 5
and refuses further calls for 6 hours, and exposes `breaker_state()` / `load_breaker()`. It performs no
database access at all. Phase 1's `fetch/driver.py` will read that state and write
`sources.config.degraded_until` through `db/repo/sources.py`.

**Why.** Finding F08 is a genuine conflict between sections: §2.3 says PoliteClient *"writes
`fetch_runs`"* and persists `degraded_until`, while §4.1 gives `fetch_runs` to the driver, §13.3
specifies this class with exactly **one** injection point (`transport`), and §13.4-1 puts all SQL in
`db/repo`. §12 Phase 0 also demands breaker *unit tests on PoliteClient*, before `driver.py` exists.
Splitting logic from persistence satisfies every one of those: the behaviour is here and testable with
no database, and the writes happen where the invariants say they belong. `source_key=None` disables the
breaker entirely, which `sources probe` needs — a probe must *report* a failure, not become degraded
because of one.

### 2026-09-19 23:05 IST — D-043 · impl · Spacing is keyed by host, and 2 s is a hard floor

**What.** `interval_for(host)` returns `max(host_intervals.get(host, 5.0), 2.0)`. Reddit's hosts default
to 2 s; everything else to 5 s.

**Why.** Finding F07. The knob §4.4 exposes is per-*source* but the state it controls is per-*domain*:
seven NPCI sources share `www.npci.org.in`, four RBI sources share two RBI hosts, three Reddit sources
share `www.reddit.com`. Keying the timestamp by host is the only way the guarantee means anything. NFR-4
states a flat "≥ 5 s between requests to the same domain" while §4.2 and §4.4 carve out 2 s for Reddit;
SYSTEM_DESIGN wins on design, so 2 s is permitted and enforced as an absolute floor — a future config
edit cannot set 0.1 s.

### 2026-09-19 23:05 IST — D-044 · impl · An unreachable or missing robots.txt is treated as permission

**What.** 404, 5xx, or a transport error on `/robots.txt` caches an "unavailable" entry for that host
and allows the request. A parsed `Disallow` raises `RobotsDisallowed`, and no page request is made.

**Why.** §4.2 requires robots.txt to be honoured but states no rule for the case where it cannot be
read. Treating unreachable as Disallow would take the entire pipeline down whenever a regulator's web
server hiccups on one file; treating it as Allow is the convention every major crawler and
`urllib.robotparser` itself follows. The permissive choice is recorded because it is a judgement, not a
reading of the spec.

### 2026-09-19 23:05 IST — D-045 · impl · The response body is read in chunks against the cap and returned as bytes

**What.** `_read_capped()` checks `content-length` first, then streams, aborting with
`ResponseTooLarge` the moment the accumulated size passes 25 MB. The bytes are returned to the caller
rather than written back onto the `httpx.Response`.

**Why.** §4.2's 25 MB cap and §10's "PyMuPDF opens untrusted PDFs" are both about not letting a remote
server decide how much memory we spend. Trusting `content-length` alone is not enough — a server can
understate or omit it — so the running total is the real check. Returning the bytes avoids assigning to
httpx's private `_content` to complete a stream in place, which was the first draft.

### 2026-09-19 23:05 IST — D-046 · impl · `allowed_hosts` is a per-call argument, checked before the request and after redirects

**What.** `get(..., allowed_hosts=...)` refuses a URL whose host is not listed, and refuses again if a
redirect lands off-list. `None` means unrestricted, and no source configures a list yet.

**Why.** §10 requires the allow-list, but no `config/*.yaml` defines one, and as specified it would
block the very documents the adapters need — RBI PDFs live on `rbidocs.rbi.org.in`, BSE attachments on
`www.bseindia.com`, neither of which is the source URL's host. Building the mechanism now and leaving
the lists empty means Phase 1 can populate them per source from what the probe actually observes,
instead of guessing hostnames today. Checking *after* redirects is the part that matters: an open
redirect on a regulator's site is the realistic attack, not a bad URL in our own config.

### 2026-09-19 23:30 IST — D-047 · impl · The probe reports; it never decides, and never degrades a source

**What.** `probe_source()` calls `PoliteClient.get()` **without** a `source_key`, catches every
`FetchError`, and returns a `ProbeResult` with a verdict. A dead source produces a FAIL row, not an
exception, so one broken source cannot stop a `--all` run (§NFR-5).

**Why.** Omitting `source_key` keeps the circuit breaker out of it: a probe exists to *tell you* a
source is failing, and tripping the breaker would then make the next real fetch skip that source for six
hours because of a diagnostic. A test asserts six consecutive probe failures leave the breaker map
empty.

### 2026-09-19 23:30 IST — D-048 · impl · HTTP 200 with zero selector hits is a FAIL

**What.** For an `html_list` source with a configured `item_selector` or `table_selector`, the probe
counts matches. Zero matches is a FAIL even when the page returned 200.

**Why.** The VERIFY markers on the RBI index and the NPCI product pages are about *selectors*, not
reachability. A site redesign returns a perfectly healthy 200 and silently matches nothing — which, in
the real pipeline, looks exactly like "no new circulars this week". That is the failure this project
exists to avoid, so the probe treats it as a failure and the exit code is non-zero.

### 2026-09-19 23:30 IST — D-049 · impl · `docs/source-notes.md` is only written under `--write-notes`

**What.** The probe always prints to stdout. `--write-notes` appends one dated Markdown block, and
refuses if the file does not already exist.

**Why.** Finding F13. §5.6 says the probe *"writes the result to `docs/source-notes.md`"* with no
contract — append or overwrite, what format, resolved from which directory — while BLUEPRINT treats the
same file as an operator-maintained "living document" that a human also writes BSE's Terms-of-Use
decision into. An application command that silently rewrites a tracked document is the wrong default;
opt-in append, refusing to create the file, keeps the human the owner of it.

### 2026-09-19 23:30 IST — D-050 · impl · The probe names the Appendix A rows it cannot resolve

**What.** `UNRESOLVABLE_BY_THIS_COMMAND` lists V8 (the legal half), V9, V12, V13, V14, V15 and V16 with
the reason and the right mechanism for each, and `render_summary()` always prints them. A test asserts
every source key in `config/sources.yaml` maps to an Appendix A row.

**Why.** Finding F15: §12 says the probe should *"print every VERIFY item as PASS/FAIL/UNKNOWN"*, but
the V-ids exist only in a Markdown table, so there is no register to enumerate, and six rows are not
source facts at all. Printing them as UNKNOWN with their actual resolution method means a clean
`sources probe --all` can never be mistaken for "every VERIFY row is resolved" — which is exactly what
the Phase 0 Definition of Done turns on.

### 2026-09-19 23:55 IST — D-051 · impl · `caps.py` resolves prices with `get_model_info()`, never `model in litellm.model_cost`

**What.** The capability probe calls `litellm.get_model_info(model)` inside a `try/except` and returns
the resolved per-token prices. It never tests membership of `litellm.model_cost`.

**Why.** Finding F14, confirmed empirically against the installed LiteLLM 1.101.0. The price map keys
Vertex **Claude** models *with* the `vertex_ai/` prefix (39 such keys) and Vertex **Gemini** models
*without* it, so `"vertex_ai/gemini-2.5-flash" in litellm.model_cost` is `False` while
`get_model_info()` returns real prices for the same string and `cost_per_token()` bills it correctly.
Since §5.6 makes an unpriceable model a hard stop for `extract-llm`, the membership test would have
bricked precisely the fallback A-6 depends on if Claude is not enabled in Model Garden. Also recorded:
`supports_response_schema` and `supports_prompt_caching` are on **`litellm.utils`**, not the top-level
module, so §5.6's `caps.supports_prompt_caching(model)` needs the deeper import. Both in
`docs/source-notes.md` under V12.

### 2026-09-19 23:55 IST — D-052 · impl · §13.4 invariants are enforced by a test, not by review

**What.** `tests/unit/test_invariants.py` parses every module under `src/regthreads/` with `ast` and
asserts: no provider SDK imported outside `extract/llm/{client,caps,batch}.py`; no `os.environ` outside
`settings.py`; no `GOOGLE_APPLICATION_CREDENTIALS` in application code; no `vertex_*` parameter passed
to `completion()`; no raw SQL outside `db/repo/` (with `api/app.py`'s `select 1` liveness ping listed
explicitly rather than tolerated silently).

**Why.** `CLAUDE.md` says to stop and write an ADR rather than break one of these, which only works if
breaking one is *noticed*. Four of the five are a one-line import away from being violated by someone
adding a feature in good faith, and a code review catches that only when the reviewer thinks to grep.
The test also fails if an allowlisted file is renamed, so the allowlist cannot quietly stop matching the
tree. All pass today.

### 2026-09-19 23:55 IST — D-053 · impl · V13 resolved offline; the fastembed listing is metadata only

**What.** `TextEmbedding.list_supported_models()` confirms `BAAI/bge-small-en-v1.5` at 384 dimensions,
MIT, 67 MB. No model was downloaded.

**Why.** Appendix A V13. Worth recording that the *listing* needs no network, because §13.4-9 forbids
network in unit tests and it would be easy to assume this check cannot be automated. Two Phase 3
consequences noted in `source-notes.md`: the model truncates at 512 tokens, and it expects a query
prefix for asymmetric search — neither is a defect, both will change how `embed/` is written.

---

## Phase 0 — post-implementation code review

An adversarial review of the Phase 0 code (five reviewers by subsystem, each finding then handed to an
independent verifier told to refute it and to reproduce before confirming) returned **21 findings that
survived verification** — 12 CONFIRMED, 9 PARTIAL — out of 24 raised. The fixes follow.

### 2026-09-20 01:40 IST — D-054 · impl · `allowed_hosts` validates every redirect hop, before contact

**What.** When `allowed_hosts` is given, `PoliteClient` sends with `follow_redirects=False` and follows
the chain itself, checking each `Location` target **before** issuing the request, capped at 5 hops.
Without an allow-list nothing changes: the client keeps `follow_redirects=True` exactly as §4.2 says.

**Why.** A confirmed **high-severity** bug in my own code. `follow_redirects=True` makes httpx walk the
whole chain inside one `send()`, so only the *final* URL was ever visible — and the old check tested
only that. Reproduced: a chain `rbi.invalid → 169.254.169.254/latest/meta-data/ → rbi.invalid` returned
HTTP 200 with the metadata body and **no exception**, because the last hop was allowed. The control was
therefore blind to the one attack it exists for, which D-046 itself calls "the part that matters". The
existing test only put the disallowed host last, so it could not catch this.
Making the change conditional on `allowed_hosts` avoids contradicting §4.2's client configuration, so no
ADR is needed. **Verified:** the link-local address is now never contacted — the `hops` list contains
only the first URL.

### 2026-09-20 01:40 IST — D-055 · impl · `InvalidRequestURL`, and a malformed URL never trips a breaker

**What.** New `InvalidRequestURL(FetchError)`. Every bad-URL path — `urlparse` raising on a broken IPv6
literal, a URL with no host, `httpx.InvalidURL` from `build_request` — now raises it, and `get()`
re-raises it *without* calling `_record_failure`.

**Why.** Two problems, both confirmed. First, `httpx.InvalidURL` is **not** an `httpx.HTTPError`, so it
sailed past `_once`'s handler and out of `get()` as an undocumented exception type; `probe_source`
catches only `FetchError`, so a single protocol-relative href like `//rbidocs.rbi.org.in/x.pdf` would
have aborted an entire `sources probe --all` run — exactly what D-047 promises cannot happen. Second,
the handling was inconsistent: two of six malformed shapes reached the breaker and four did not. It is
now uniform and deliberately *not* counted, because a bad href in one page is our bug, not the source
being down, and degrading a healthy regulator for six hours over it would be wrong.

### 2026-09-20 01:40 IST — D-056 · impl · robots.txt is size-capped and never followed off-host

**What.** The robots fetch streams through `_read_capped` with its own 512 KB cap, refuses to follow a
redirect to a different host (treating it as "no robots file"), follows a same-host redirect one hop,
and maps every failure to "unavailable".

**Why.** Confirmed: the old code called `self._client.get()` with no cap and then `response.text`, so a
42 MB `/robots.txt` was buffered and decoded twice — the one download in the system that ignored the
cap D-045 exists to enforce, from the same untrusted hosts as everything else. Following a redirect
off-host was worse than pointless: another site's `Disallow` has no authority over this one, and obeying
it lets any host with an open redirect switch our crawler off.

### 2026-09-20 01:40 IST — D-057 · test · Two backoff tests could not fail

**What.** `test_backoff_is_bounded` asserted `max(slept) <= 30.0` over a **3-attempt** run whose series
never approaches 30 s — it passed for any cap. It now runs 8 attempts and asserts equality with 30.0.
`test_backoff_grows_between_attempts` filtered `clock.slept` by magnitude, which also catches per-host
spacing sleeps, so a constant backoff could still look like a growing series; it now captures tenacity's
waits through a sleep spy with spacing set to zero, so the assertion sees only retry backoffs.

**Why.** A test that cannot fail is worse than no test: it reports coverage of a property nothing
checks. Both were mine, and both were flagged by the review rather than by me.

### 2026-09-20 01:50 IST — D-058 · impl · `probe_source` catches every exception, not just `FetchError`

**What.** The body of `probe_source` is wrapped in a broad `except Exception`, and body inspection is
split into a `_inspect()` helper so a failure there also becomes a FAIL row. Fixture writing catches
`OSError` separately.

**Why.** Confirmed **high severity**. D-047 promises that one bad source produces a FAIL row and the
`--all` run continues, but the code caught only `FetchError` — and a `FetchError` is far from the only
way a source can misbehave. An invalid CSS selector in `config/sources.yaml` raises
`SelectorSyntaxError` out of `soup.select()` and aborted the entire run. Reproduced, then reproduced
again after the fix: `verdict=FAIL`, `note="SelectorSyntaxError: Malformed attribute selector…"`, run
continues. A broad `except` is usually a smell; here it is the contract.

### 2026-09-20 01:50 IST — D-059 · impl · A genuine multi-branch union is refused, not silently erased

**What.** `simplify_schema` raises `ValueError("unsupported union of N non-null branches")` when two or
more non-null branches remain. It also now recurses into `additionalProperties`.

**Why.** Two confirmed bugs in one function. The union branch rebuilt the node with an `"anyOf"` key,
but `anyOf` is not in `_KEPT_KEYWORDS`, so the very next loop dropped it — leaving `{}`: a field the
model may fill with *anything*, still listed in `required`, with its nullability silently discarded.
§5.6's keyword set genuinely cannot express a multi-branch union, so there is nothing honest to emit;
failing when the schema is built costs a stack trace, whereas an unconstrained extraction field costs
wrong data that validates. Separately, `additionalProperties` was kept but never walked, so a `$ref`
inside a `dict[str, Model]` field survived after `$defs` was dropped — a dangling reference sent to the
provider. A new test asserts the general property: **no field in the probe schema is ever empty.**

### 2026-09-20 01:50 IST — D-060 · impl · A provider response with no choices raises `LlmError`

**What.** `call_llm` checks `choices` before indexing and raises `LlmError(f"{model}: provider returned
no choices")`; `message` and `content` are read defensively.

**Why.** Confirmed **high severity**. `response.choices[0]` raises `IndexError` on a safety block, a
filtered completion or a truncated stream — all things providers really return — and `IndexError` is
not caught by `run_probe`, whose docstring promises it never raises. The first thing the owner runs
against a brand-new Vertex project is `llm probe`, which is exactly where an unhelpful traceback is
most expensive.

### 2026-09-20 01:50 IST — D-061 · test · The `anyOf` assertion was locking in the bug

**What.** `test_rejected_keywords_are_dropped` listed `anyOf` among the keywords that must not survive.
Removed, and replaced with a real union case, a `dict[str, Model]` case, and a property test that no
field simplifies to an empty schema.

**Why.** `anyOf` is not one of §5.6's rejected keywords; asserting its absence described the erasure bug
as if it were the specification. The test passed *because* the code was wrong.

### 2026-09-20 05:25 IST — D-062 · impl · A blank `.env` line means "unset" for every non-string setting

**What.** A `model_validator(mode="before")` drops empty-string values for any field whose annotation is
not `str`/`SecretStr`, so the declared default applies. It replaces the two-field
`_blank_optional_number_is_none` validator. Blank **strings** are preserved on purpose —
`CONTACT_EMAIL=` genuinely means "not set yet", and the `require_*` accessors depend on seeing that.

**Why.** Confirmed: only the two price fields were handled, so `SMTP_PORT=` — a line an operator might
plausibly blank, since `.env.example` labels the digest block "optional (Phase 4)" — raised an unhandled
`ValidationError` out of the Typer callback and killed *every* sub-command, including
`regthreads db --help`, with a message that never mentioned `.env`. The callback now also catches the
error and reports `invalid configuration (check .env)` with exit 2, instead of a pydantic traceback.

### 2026-09-20 05:25 IST — D-063 · impl · `TZ` is validated at construction

**What.** A `field_validator` on `tz` constructs `ZoneInfo(v)` and re-raises as
`TZ is not a known timezone: …`.

**Why.** `tz` was a free string that reaches `ZoneInfo` in `cli.py` and `BlockingScheduler` in
`scheduler.py`. A typo surfaced as a `ZoneInfoNotFoundError` from inside a scheduled job — the digest
failing at 08:00 IST is the worst possible time to learn that `Asia/Calcutta` was misspelled.

### 2026-09-20 05:25 IST — D-064 · impl · Redaction: the depth guard redacts, and namedtuples are rendered as mappings

**What.** `_redact` returns `REDACTED` when it hits the depth limit rather than the raw value, and a
namedtuple is converted with `_asdict()` before walking.

**Why.** Two confirmed defects in the one component that must never be the thing that fails. The depth
guard — added to stop a cyclic structure hanging the logger — returned the value *unmasked*, so a
secret nested past level 6 was logged in full: a safety check that was itself a leak. And
`type(value)(rebuilt)` raised `TypeError` on any namedtuple, because the constructor takes N positional
fields rather than one list, and that exception escaped the processor chain into the caller. Rendering
as a mapping fixes both and gains something the reviewer did not ask for: a namedtuple's **field names**
become visible to the key pattern, so a `password` field is now redacted where a tuple had no keys to
match on.

### 2026-09-20 05:25 IST — D-065 · impl · One log format per run, JSON unless stderr is a terminal

**What.** `configure_logging` routes standard-library records through
`structlog.stdlib.ProcessorFormatter` with the same processor chain, and the entrypoints pass
`json_output=json_logs or not sys.stderr.isatty()`. `create_app()` configures logging itself.

**Why.** Confirmed against §NFR-6. `configure_logging` defaulted to JSON but `cli.py` passed
`json_output=json_logs`, i.e. **False**, and `docker-compose.yml` never passes `--json-logs` — so the
containers emitted console-rendered text, exactly contradicting the requirement and the module's own
docstring. Verified after the fix: every line from the api and scheduler containers is JSON, including
uvicorn's access log and APScheduler's own messages, which previously bypassed the renderer entirely.
`create_app()` calls it because `uvicorn regthreads.api.app:app`, gunicorn and reload workers never
touch the CLI callback and would otherwise run with the §10 redaction processor absent.

### 2026-09-20 05:25 IST — D-066 · impl · `sources sync` preserves runtime keys inside `sources.config`

**What.** `config` left `_SYNCED_COLUMNS`; the upsert now sets
`config = excluded.config || jsonb_strip_nulls(jsonb_build_object('degraded_until', sources.config->'degraded_until'))`.

**Why.** A confirmed data-loss path. `sources.config` has two owners: §4.4 fills it from YAML while §4.2
has the circuit breaker write `degraded_until` into the same jsonb. A wholesale
`config = excluded.config` therefore erased a breaker that tripped ten minutes earlier, silently
bringing a degraded source back into rotation on the next startup sync. It had not bitten yet only
because D-042 keeps the breaker in memory through Phase 0 — it would have bitten the moment Phase 1
persisted it. Verified against the live database: `degraded_until` survives a sync while the YAML keys
still update. The alternative, giving `degraded_until` its own column, would change the §3 DDL and needs
an ADR; this does not.

### 2026-09-20 05:25 IST — D-067 · test · Column types and nullability are compared, and unit tests are isolated from the environment

**What.** `test_models_match_db.py` now compares each mapped column's **type** and **nullability**
against `information_schema`, not just its name. A new `tests/unit/conftest.py` strips every
`Settings` field name from `os.environ` for each unit test, and the two `.env.example` tests resolve
their path from the `repo_root` fixture instead of the working directory.

**Why.** Both confirmed test gaps. The schema suite claimed "the live schema must match §3 exactly"
while comparing only names, so a `REAL` mapped as `Float` or a `text[]` mapped as `Text` would pass and
fail later as an `IntegrityError` — the check immediately found one real mismatch, `Event.search_tsv`
declared non-Optional against a nullable column. And `Settings(_env_file=None)` stops the *file* being
read but not the *environment*, so a developer with `LLM_MODEL` exported got different results from CI
while the helper's docstring promised isolation. Verified: the suite now passes with hostile values
exported.

### 2026-09-20 05:25 IST — D-068 · impl · The scheduler service uses `restart: on-failure`

**What.** `docker-compose.yml` changes the scheduler from `unless-stopped` to `on-failure`.

**Why.** With `SCHEDULER_ENABLED=false` the process exits 0 by design, and `unless-stopped` restarted it
in a tight loop forever. `on-failure` leaves a deliberate clean exit alone while still restarting a real
crash. No code change, which is why it was preferred to parking the process on a signal.

---

## Specification audit — completed pass

### 2026-09-20 05:40 IST — D-069 · spec · The audit was re-run to completion: 115 findings

**What.** The first audit pass lost 43 verifications to a usage limit. It was resumed once the limit
reset; all 159 agents completed. `docs/spec-findings.md` is regenerated from the complete run:
**115 findings survived** (10 CONFIRMED, 105 PARTIAL) and **34 were rejected** as non-defects.

**Why.** An audit with a 27% hole in its verification is worse than no audit, because the gaps look
like clean ground. The three entries below are the newly confirmed findings that affect decisions
already taken or that the owner needs to rule on.

### 2026-09-20 05:40 IST — D-070 · defer · `merge_refused` is missing from the `alert_kind` enum; a Phase 3 migration adds it

**What.** §6.6 raises `alert 'merge_refused'` when it refuses an over-large thread merge, but §3.1's
`alert_kind` enum has no such value — verified on PostgreSQL 16: `insert into alerts(kind,…) values
('merge_refused',…)` fails with *"invalid input value for enum alert_kind"*. `0001_initial` is **not**
being changed. A Phase 3 migration will `ALTER TYPE alert_kind ADD VALUE 'merge_refused'` alongside the
code that raises it.

**Why.** §13.3 item 2 and the Phase 0 Definition of Done both say `0001_initial` is the §3 DDL
*verbatim*, and D-020 makes that guarantee mechanical — a diff against §3 is empty by construction, and
a test enforces it. Editing the enum now would break that contract in Phase 0 to fix a bug that first
bites in Phase 3. Adding an enum value is an ordinary migration, so deferring costs nothing and keeps
the invariant. Two adjacent points from the same finding, recorded so Phase 3 does not rediscover them:
refused merges are recorded nowhere the §11.4 backtest can read (a `reason->>'refused'` row in
`thread_merges` would do it without a new table), and the §8.2 budget *warning* and budget *exhausted*
alerts share the kind `budget`, so their `kind:source:date` fingerprints collide and the warning
suppresses the exhaustion alert for that day.

### 2026-09-20 05:40 IST — D-071 · defer · `allowed_hosts` is populated in Phase 1, from what the probe observes

**What.** §10 checks off an SSRF allow-list that no `config/*.yaml` defines. The mechanism exists
(D-046) and is tested; no source configures a list, so it is inert.

**Why.** The values cannot be guessed, and guessing them breaks fetching: RBI legitimately redirects
across `rbi.org.in` → `website.rbi.org.in` → `rbidocs.rbi.org.in` (§4.3), so an allow-list invented
today would block the PDFs the adapter exists to download. `sources probe` records the final URL of
every redirect it follows, which is exactly the observed data needed to populate the lists — so this
waits for a probe run, in keeping with §13.4-11.

### 2026-09-20 05:40 IST — D-072 · blocked · PyMuPDF is AGPL-3.0 and this application serves a web UI — **owner decision**

**What.** §1.1 specifies PyMuPDF for PDF text extraction. PyMuPDF is **AGPL-3.0**. §7 specifies a web
UI and JSON API. AGPL §13 triggers on *network interaction*, not distribution.

**Why it matters.** While RegThreads runs for one person on a private machine, this is a non-issue —
§NFR-7 and A-1 both say single user. The obligation attaches the moment the UI or `/search` is reachable
by anyone else: a colleague, a client, a hosted demo. At that point the whole application becomes
AGPL-obligated source. No other dependency in §1.1 reaches that far (feedgen is LGPLv3+, which linking
does not infect the same way).

**What has been done about it:** nothing yet, deliberately — this is a licensing choice, not an
engineering one. The mitigation is already in the design: §9 confines PDF text extraction to
`parse/pdf.py`, so swapping to `pypdf` or `pdfplumber` (accepting worse layout fidelity on the
two-column circulars where PyMuPDF is genuinely better) stays a one-file change. **The owner should
either accept AGPL on the record because v1 is private, or decide now to avoid PyMuPDF**, since Phase 2
is where `parse/pdf.py` gets written and the cost of switching only grows.

### 2026-09-24 IST — D-073 · spec · Correction: BSE's official RSS feed is **also** unusable, so no BSE source is added

**What.** The BSE research recommended replacing the unofficial JSON endpoint with BSE's own
Corporate Announcements RSS feed. Measured on 2026-09-24, that feed returns **HTTP 403** to a
self-identifying User-Agent — with and without a proper `Accept` header. `bse_announcements` stays
disabled and **no replacement source is added**.

**Why this is recorded as a correction rather than quietly dropped.** The earlier recommendation was
made on the strength of BSE's own words ("subscribe… without having to visit the website repeatedly")
and was reported to the owner as the easy answer. It was wrong in one respect I had not tested: BSE's
edge blocks on the User-Agent, so even the channel BSE advertises for automated retrieval is closed to
a client that says who it is. The only way through is to present a browser User-Agent, which is the
precise behaviour that made the unofficial endpoint unacceptable in the first place — so the compliant
option and the working option do not overlap. The company layer falls back to §4.3's stated plan for
exactly this case: newsroom feeds plus RBI press releases.

---

## Live source verification — 2026-09-24

### 2026-09-24 IST — D-074 · impl · The contact address moves from the User-Agent to the `From` header

**What.** `PoliteClient` sends `User-Agent: regthreads/0.1.0` (plus `(+REPO_URL)` when set) and
`From: <CONTACT_EMAIL>` on every request. §4.2 specifies
`regthreads/0.1 (+<url>; contact: <email>)` instead.

**Why.** Forced, and an improvement. Every RBI URL returned **HTTP 418** to §4.2's exact string.
Measured one request at a time: `curl/8.18.0` → 200; `regthreads/0.1 (contact)` → 200;
`regthreads/0.1 (<email>)` → 200; `regthreads/0.1` + `From:` → 200; only the literal
`contact: <email>` sequence inside the User-Agent → 418. It is an Azure Front Door WAF signature, not
TLS fingerprinting, rate limiting or IP reputation.

The address belongs in `From` regardless: RFC 9110 §10.1.2 defines it as *"an Internet email address
for a human user who controls the requesting user agent"*. So this is not a way around a block — it is
the header HTTP provides for exactly this, and NFR-4's requirement ("a descriptive User-Agent with
contact address") is still met in full, on every request, with no browser impersonated. Had the only
workaround been a fake Chrome User-Agent, the answer would have been to leave RBI unreachable and say
so. A unit test asserts `contact:` never reappears in the User-Agent.
**Result: RBI went from 4 FAIL to 4 PASS.**

### 2026-09-24 IST — D-075 · spec · `website.rbi.org.in` is retired; assumption A-3 is inverted

**What.** `rbi_circular_index` and `rbi_drafts` now point at
`https://www.rbi.org.in/scripts/BS_CircularIndexDisplay.aspx` and
`https://www.rbi.org.in/scripts/DraftNotificationsGuildelines.aspx` (RBI's own misspelling preserved),
taken from RBI's navigation menu.

**Why.** Every path on `website.rbi.org.in` — including `/robots.txt` — 301s to the `www.rbi.org.in`
**homepage**, a blanket redirect with no per-page mapping. A-3 supposed the legacy site might be dead
after the 2024-25 redesign; the opposite happened. An adapter left pointing at the old host would have
returned 200 and silently parsed the homepage on every run — a failure that looks exactly like "no new
circulars". §4.4's guessed pagination `{param: delta, page_size: 50}` also does not exist: the archive
is an ASP.NET postback driven by `__VIEWSTATE` and `hdnYear`/`hdnMonth`, which is recorded in the config
so backfill is planned rather than discovered.

### 2026-09-24 IST — D-076 · spec · NPCI's real URLs come from its sitemap — and return 403

**What.** The five NPCI sources now point at `https://www.npci.org.in/circulars/<product>`, from NPCI's
own `sitemap.xml`. All five return **HTTP 403**. V7 stays FAIL.

**Why.** The first probe's 200s were an artifact: `/what-we-do/<product>/circular(s)` are not real URLs
at all — `what-we-do` appears nowhere in NPCI's 206-entry sitemap — and NPCI's SPA catch-all answers
*every* unknown path with the same ~7 KB shell. That is both why the selectors matched nothing and why
the source looked healthy. Pointing at the real URLs converts a silent false positive into an honest
403, which is strictly better. The data endpoint behind the SPA could not be observed (the shell
references a bundle hash that itself returns HTML, so React never boots and no XHR is issued), and
§13.4-11 forbids guessing it. Worth one retry from an Indian IP before concluding NPCI is closed.

### 2026-09-24 IST — D-077 · impl · Reddit sources disabled; `robots.txt` is `Disallow: /`

**What.** All three `reddit_*` sources ship `enabled: false`.

**Why.** `reddit.com/robots.txt` is, in full apart from comments, `User-agent: *` / `Disallow: /` — no
`Allow` lines, no per-agent exceptions. §13.4 requires robots.txt to be honoured, and `PoliteClient`
refused all three before a request went out, which is the machinery working exactly as intended. The
sanctioned route is Reddit's OAuth API under its Developer Terms, which means registering an app and
accepting terms — a design decision with credentials attached, so it wants an ADR rather than a config
toggle. §0.1's FR-5 community layer is unavailable until then.

### 2026-09-24 IST — D-078 · impl · Entrackr and Economic Times resolved; Moneycontrol left unresolved

**What.** Entrackr moves to `https://entrackr.com/rss` (its own autodiscovery tag; `/feed/` 404s).
Economic Times' placeholder is replaced with
`https://economictimes.indiatimes.com/industry/banking/finance/rssfeeds/13358259.cms` and **enabled**.
Moneycontrol keeps its placeholder and stays disabled.

**Why.** The ET feed was chosen from ET's own published index at `/rss.cms` — the two `/prime/` fintech
feeds are paywalled and `/news/economy/` is macro rather than payments/lending; the chosen feed returned
50 current items with a UPI story at the top. Moneycontrol returns **403** to a self-identifying client
on `/robots.txt` itself, so neither its crawl policy nor its RSS index could be observed. Third-party
aggregators recite a `/rss/` URL pattern, and §13.4-11 exists precisely to stop that being hardcoded —
ET covers the same beat, so the gap costs little.

### 2026-09-24 IST — D-079 · setup · The LLM route switches to `gemini/` (Google AI Studio)

**What.** On the owner's instruction, the first deployment targets LiteLLM's **`gemini/`** provider
instead of `vertex_ai/`. `.env.example` documents both routes and the three priced candidates;
`LLM_MODEL` stays empty until the probe passes.

**Why.** It removes four owner-side prerequisites from the critical path — service-account JSON, GCP
project, serving region, and Model Garden enablement (Appendix A V16 disappears entirely) — and leaves
one: a `GEMINI_API_KEY` from Google AI Studio, free tier. A-6 anticipated exactly this: *"the model is a
config string and no provider SDK is imported"*, so the switch is a `.env` change and touched no call
site. Verified offline that it is a real option rather than a hopeful one: all three candidate models
support native JSON-schema output and prompt caching, and all three are priced by LiteLLM, so
`cost_source` will be `litellm` and no `LLM_PRICE_*` override is required. At §NFR-2's 50 items/day the
cheapest projects to **~$1.62/month** against §NFR-3's $10 cap.

Note for the record: the owner's phrasing was "no vertex key needed", which is true — but a
**`GEMINI_API_KEY` is still required**. That is stated plainly rather than assumed away.

### 2026-09-24 IST — D-080 · impl · A missing provider credential is reported by name, and never becomes a setting

**What.** `Settings.missing_provider_credential(model=None)` maps a provider prefix to the environment
variable LiteLLM authenticates with (`gemini` → `GEMINI_API_KEY`, accepting `GOOGLE_API_KEY` as the
alias LiteLLM also honours) and returns its name when absent. `llm probe` checks it — for `--model`
candidates too — and prints *"GEMINI_API_KEY is not set… create one at aistudio.google.com/apikey"*.

**Why.** §13.4-7 keeps provider credentials out of application code, so none of them is a `Settings`
field — a test asserts that. But "not a field" previously meant the first failure an operator saw was
whatever 401 the provider returned, on the one command most likely to be run before the credential
exists. Checking **presence only** — never the value, never stored, never passed on — gives an
actionable message while keeping the secret out of the application object entirely, the same way
`GOOGLE_APPLICATION_CREDENTIALS` is handled.

### 2026-09-24 IST — D-081 · test · Unit tests clear provider credentials, not just `Settings` fields

**What.** `tests/unit/conftest.py` also strips every variable in `PROVIDER_CREDENTIAL_ENV`.

**Why.** Found by two failing tests. `load_dotenv_into_environ()` — which the Typer callback runs — exports
the repo's own `.env` into `os.environ` for the **rest of the pytest process**, so a CLI test leaked
`GOOGLE_APPLICATION_CREDENTIALS` into every test that ran after it and a credential-absence assertion
passed or failed depending on file order. The isolation fixture covered `Settings` fields only, and
these deliberately are not fields. Verified by running the CLI tests first and the settings tests
second.

---

## UI — built ahead of the pipeline, against sample data

### 2026-11-28 IST — D-082 · impl · The §7 pages are built now, while the repo is still in Phase 0

**What.** `/`, `/events/{id}`, `/threads/{id}` and `/sources` exist as Jinja2 + HTMX pages in
`api/pages.py`, with read queries in `db/repo/{events,threads,llm}.py` and `sources.list_with_health`.
No adapter, parser or extraction stage was started.

**Why.** On the owner's instruction. It does not break the phase order: §12 states *"API/UI work can
proceed against dev_seed.py data while adapters are built"* and lists UI work as the one exception to
strict sequencing. The pages read the §3 tables as they are, so they will show real documents the day
Phase 1 writes some, with no change. `/digests`, `/review` and the JSON `/api/v1/*` routes are **not**
built: they depend on write paths (digest rows, the review endpoint and its API key) that belong to
their phases.

### 2026-11-28 IST — D-083 · impl · Sample data is loud, synthetic, and refuses a real archive

**What.** `scripts/dev_seed.py` (named in §9) loads 16 illustrative documents and 4 threads with dates
relative to today. Reference numbers use a 9xxx sequence, URLs point at `sample.invalid`, and the
script writes `pipeline_state['dev.seed']`, which puts a "Sample data" band on every page. It exits
without writing if the archive holds any non-sample event. `--clear` removes everything it wrote.

**Why.** A regulatory monitor that shows invented circulars without saying so is worse than an empty
one. The marker lives in the database rather than in a flag or an environment variable so the warning
cannot be separated from the rows it describes. With no sample loaded the briefing shows a designed
empty state that explains why and how to load one.

### 2026-11-28 IST — D-084 · spec · "Us" is a cookie of entity-type codes, and unknown is a third answer

**What.** The reader picks the entity types their company holds; the choice is stored in an
`rt_as` cookie (codes joined by `.`) and nowhere on the server. A document is *addressed to you* when
a listed code covers one of yours (§4.7: the code itself, any ancestor, or `RE_ALL` for RBI entities)
and you are not in `applies_to_exclusions`. When no profile is set, or a document has no extracted
addressees, the answer is **unknown** and is shown as such.

**Why.** "Does it apply to us" is one of the three questions in A-1, and §7 only provides an
`applies_to` filter that makes the reader re-enter their own identity on every visit. A cookie keeps
NFR-7 intact (single user, no accounts, no personal data stored). Unknown has to be its own state
because the dangerous failure is a document the rules could not read being presented as "not
addressed to you". The separator is `.` because a comma is escaped inside a cookie value, which a test
caught.

### 2026-11-28 IST — D-085 · impl · The briefing leads with deadlines, and a thread shows one date

**What.** `/` opens on a three-month calendar and a "Coming into force" list, with the change log
below. For a document in a thread, only the member that sets the thread's *current* effective date
appears in that list, so an extended deadline is shown once, at its new date, with the old one struck
through. A draft's date is labelled as the close of consultation, not as coming into force.

**Why.** §7 describes `/` as a change-log table. The order was inverted because the date is what the
reader acts on, and §8.1 already puts "Effective in the next 30 days" first in the digest for the same
reason. Known limit, marked in the code: a thread member with its own, different obligation date (an
NPCI implementation circular, say) is not listed separately; it is visible on the thread page.

### 2026-11-28 IST — D-086 · impl · Search on the pages is keyword-only for now

**What.** `?q=` matches `events.search_tsv` with `websearch_to_tsquery`, plus a substring match on the
reference number, newest first.

**Why.** §7's hybrid search needs embeddings, which are Phase 3. The reference-number match is there
because full-text tokenisation splits `RBI/2026-27/41` unpredictably, and pasting a reference number
is the most likely thing a reader searches for.

### 2026-11-28 IST — D-087 · setup · HTMX, the font and six icons are vendored into `api/static`

**What.** `htmx.min.js` 2.0.4, Archivo (variable, OFL) and a few Tabler outline icons (MIT, inlined in
`_ui.html`) ship inside the package. Nothing is loaded from a CDN at run time and no dependency was
added to `pyproject.toml`.

**Why.** The API container has no reason to need the internet to render a page, and §1 chose HTMX
specifically to avoid a JavaScript build step. The profile dialog uses the browser's Popover API and
the filters are an ordinary GET form that HTMX merely enhances, so the pages work with scripts off.

### 2026-11-28 IST — D-088 · impl · A user-perspective review changed how dates are stated, not how they look

**What.** An independent reviewer drove the running pages as the reader (desktop and phone, keyboard,
dark mode) and reported 17 findings. The ones that changed behaviour:

- A **phased** document's headline date is only its first phase (§5.2 rule 5). Every place that shows
  it now says whose phase it is, how many dates there are and when the next one falls, and warns that
  the reader's own date may be later. The scope text is free-form, so it is deliberately *not* matched
  to the reader's entity types.
- A thread root whose date was **moved** by a later document shows the old date struck through and
  the current one in its place, in the change log and on its own page.
- Obligations flagged for review with **no date** get their own slot above the dated list
  (`events.undated`), because something with no date cannot appear on a calendar and was otherwise
  only in the log.
- A **consultation** deadline is worded "comments close" everywhere and counted separately from
  obligations.
- An issuer or review filter lifts the default payments-and-lending restriction, so `?issuer=SEBI` no
  longer dead-ends; the default is stated beside the filters.
- Search matches who a document is addressed to (entity code, label or alias), escapes `%` and `_`,
  and shows results first without the calendar.
- The filter bar moved above everything it filters, so it no longer jumps when the lists resize.

**Why.** Every one of these is a way the page could have told a compliance reader something false or
let them miss something, which matters more here than any visual defect. **Not done, by choice:**
type-to-filter in the entity picker (needs script for 50 items; "Clear all" and Enter-to-save were
added instead), a per-source reason for "switched off" on `/sources` (the reason lives in
`docs/source-notes.md`, not in the `sources` table, and adding a column changes the §3 DDL), and
choosing the reader's phase automatically.

### 2026-11-29 IST — D-089 · impl · The pages are rebuilt to the owner's chosen design and palette

**What.** The calendar-led design of D-085 is replaced. The briefing now opens on a count of deadlines,
a 120-day **timeline** of dates, and a countdown **dial** for the one to act on first, with panes for
what is new, whether collection is working, and rules with no date. A collapsed guide and a
first-visit tour (`static/tour.js`) explain the page. The palette is the Visme article's scheme 16,
"Sleek and Futuristic" (`#2C3532 #106466 #D8B08C #FFCB9B #D2E9E3`); the type is Hanken Grotesk
(the prototype used Inter; it was replaced as too widely used to give the product a face of its own). `month_grids`
and `horizon_end` are deleted; `horizon_pos`, `month_ticks`, `todo_line` and `kind_word` replace them.
All of D-088's behaviour is kept. `DESIGN.md` is rewritten to match.

**Why.** The owner judged the first design dated, then chose this direction and this palette from an
interactive prototype that offered all 50 of the article's schemes. Three things were decided in
building it for real rather than copying the prototype:

- The prototype's timeline was driven by script. Here a date on the timeline is an ordinary link
  (`?pick=<id>`) that HTMX swaps in place, so the page still works with scripts off (D-087), and the
  choice survives a reload and can be shared.
- The palette has no red. "Soon" is the peach with dark text and a sand edge, because peach alone
  disappears on the pale ground; warnings use a brown derived from the sand. Urgency is therefore
  carried by warmth and by words, not by an alarm colour.
- The tour is the one piece of custom script. It is optional by construction: it only reads the page,
  remembers a single flag in `localStorage`, and skips any pane the current page does not have.

The wording moved to the reader's vocabulary at the same time ("applies to you", "deadline", "open for
comments", "story"), because the owner found the earlier labels hard for a first-time user.
