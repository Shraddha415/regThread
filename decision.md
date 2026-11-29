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

### 2026-11-29 IST — D-090 · impl · The adapter contract differs from the §4.1 snippet in three small ways

**What.** (1) Adapters receive a frozen `SourceView` and `RawDocRef` (Pydantic) instead of ORM rows;
`EventStub` is a Pydantic model holding exactly the fetch-time columns of `events`. (2) `list_items` takes a
`RunState` rather than a `FetchRun`: the previous run's ETag / Last-Modified go *in*, and the response's
validators, status, listing hash and 304 flag come *out* for the driver to persist. The adapter makes its
one conditional request through `RunState.listing_request()`. (3) `ListingItem` gained `inline_body` /
`inline_mime`, for a listing that already carries the document.

**Why.** (1) is finding F044: §4.1 names `Source`/`RawDocument`/`FetchRun`/`EventStub` and no section
defines them, and an ORM row would give an adapter a session-bound object it could use to reach the
database (§13.4-2). (2) is D-041 made concrete: a `FetchRun` is the *current* run, so it cannot be where
the *previous* validators come from, and the contract left no way for the validators of this response to
reach `fetch_runs`. (3) is D-091. All three are covered by `tests/unit/test_adapters.py`, and
`test_invariants.py` now fails if an adapter imports the repo, the engine, `httpx`, a PDF library or
`open()`s a file.

### 2026-11-29 IST — D-091 · impl · RBI's RSS `<description>` is the document; the landing page is a fallback

**What.** For `rbi_notifications` and `rbi_press_releases` the feed's `<description>` (a CDATA HTML table)
is stored as the document (`inline_body`) when it holds at least 200 characters of text; otherwise the
driver downloads the landing page. `rbi_circular_index` and `rbi_drafts` have no body in the listing, so
the index points at `NotificationUser.aspx?Id=<n>&Mode=0` and the drafts adapter at the PDF on the row.

**Why.** The saved feed (`tests/fixtures/rbi_notifications/listing.xml`, taken live on 2026-09-24) carries
the whole circular — reference, date, addressee, body — so a second request per item would fetch text we
already hold, at 5 s spacing, from a site whose WAF already rejects one User-Agent form (D-074). §4.3's
"landing page → first `<a href*=rdocs…PDF>`" chain therefore applies only to the fallback and to the index
backfill. **V5 (landing → PDF selectors) is still open** and nothing was fetched tonight to resolve it; the
fallback path is exercised only by a synthetic page in the tests. The index's `Id` equals the feed link's
`Id` (13712 is `RBI/2026-2027/269` in both fixtures), which is what lets the two sources share one
`raw_documents.url` and deduplicate.

### 2026-11-29 IST — D-092 · impl · Listing metadata reaches an event that another source created

**What.** When the circular index lists a document that the feed already delivered, the driver calls
`fetch.attach_listing_metadata`, which writes the index row's `circular_number`, `department` and
`meant_for` into `extraction_meta.fetch` — only when that key is empty, never on a `reviewed` row — and
puts a `rules_done` event back to `pending` so the rules run again with the new hints.

**Why.** §4.3 makes the index's *Meant For* the authoritative addressee (0.9) and *Department* a relevance
hint, but the feed usually wins the race, and "known item → skip" would have thrown the metadata away. Write
once keeps it idempotent: a second index run changes nothing. Re-running the rules is safe (§13.4-8).

### 2026-11-29 IST — D-093 · impl · Feeds are parsed with lxml, not `feedparser`, and zone-less dates are IST

**What.** `fetch/rss.py` reads RSS and Atom with lxml (entities unresolved, no network). A feed date with no
zone is read as Asia/Kolkata; SEBI's `23 Sep, 2026 +0530` (not RFC 822) has its own parser.

**Why.** `feedparser` parses a zone-less `pubDate` as UTC, and RBI publishes IST wall-clock times with no zone
(`Wed, 23 Sep 2026 16:55:00`), so every RBI document would be 5½ hours early; it also sanitises the HTML in
`<description>`, which for RBI is the circular (§13.4-10). `feedparser` stays a declared dependency.

### 2026-11-29 IST — D-094 · impl · Every download is spooled; the parse runner deletes what retention forbids

**What.** The fetch driver writes every document to `DATA_DIR/raw/<hh>/<sha256>.<ext>` and records the
relative `storage_path`. The parse runner reads it back and then applies the source's retention: `full`
keeps text and file; `excerpt` stores ≤ 300 characters in `raw_documents.text` *and* `events.excerpt`,
deletes the file and clears `storage_path`; `metadata` stores nothing. The full text of the last two is
returned in memory (`ParseResult.transient_texts`) and handed to the rules stage of the same tick.
`parsed` is recorded by `text_method ≠ 'none'`, so a `metadata` document (no text) is not re-parsed.

**Why.** §13.4-5 says retention is enforced in `parse/runner.py`; for the runner to enforce anything the
bytes must exist when it runs, and §4.1 says the driver writes them "only when `retention='full'`", which
would leave the parse stage nothing to read for an excerpt source. Spooling then purging satisfies both and
`test_parse_stage.py::test_excerpt_retention_never_keeps_a_body_or_a_path` proves the end state. **Known
limit:** if the rules stage runs in a *later* tick than the parse of an excerpt source, it sees only the
300-character excerpt; Phase 4 (the first excerpt source) must run both in one tick, which `pipeline.tick`
already does. A `rules` run with no in-memory text for such a document degrades rather than fails.

### 2026-11-29 IST — D-095 · impl · Only listing failures trip the breaker; its state persists in `sources.config`

**What.** The driver loads `consecutive_failures` and `degraded_until` from `sources.config` before a run,
hands them to the `PoliteClient`, and writes them back after (`repo/sources.save_breaker`). Only the
*listing* request carries `source_key`, so only its failures count; a document download failure makes the
run `partial` (or `error` if nothing was ingested) but does not move the breaker. An open breaker means no
request and no `fetch_runs` row. `consecutive_failures` joins `degraded_until` in the keys `sources sync`
preserves.

**Why.** D-042 said the driver would persist the breaker, and D-066 protects `degraded_until` from a sync;
but a CLI invocation is a fresh process, so an in-memory failure count never reaches 5 unless it is stored
too. Counting document failures would let five 404 PDFs take a whole regulator offline for six hours, which
§2.5 does not intend ("a source fetch failure"). The `alerts` row §4.2 asks for waits for Phase 5's
`health/alerts.py`; until then the open breaker is a structured log line and `/sources` shows the last error.

### 2026-11-29 IST — D-096 · impl · A run ingests at most 50 new documents

**What.** `config.max_new_per_run` (default 50) caps one run; the remainder is taken by the next run.

**Why.** NFR-4 politeness: a first run against the circular index or SEBI's feed would otherwise download
every item at 5 s spacing in one job. Backfill (Phase 5) raises it per source. Not in §4.1.

### 2026-11-29 IST — D-097 · impl · Re-key on `extract-rules`, merge on conflict by deleting the newer duplicate

**What.** The rules stage sets `dedup_key = "{issuer}:{canonical reference}"` for regulator fact events. If
another event already holds that key or `(issuer, reference_number)`, the **older** survives (a `reviewed`
row always does) and the other is deleted; the survivor records the loser's URL in
`extraction_meta.duplicate_urls`. The loser's `raw_documents` row stays, so `raw_documents.url` still
makes the driver skip that URL.

**Why.** The task and §5.0 say re-key; finding F050 argues for keeping the URL key permanently. Re-keying
was the instruction, so it is done, with F050/F051's corrections applied: the collision happens at the
re-key (not at insert, where the reference is NULL), "links the newer raw document" is dropped because
`events.raw_document_id` is a scalar, and the loser is *removed* rather than marked `skipped` because a
skipped duplicate would still appear in the UI's change log. Re-running creates nothing: `pending` events
are the only input and a merged pair leaves one `rules_done` row.

### 2026-11-29 IST — D-098 · impl · Reference grammar: what was changed from §5.1 and why

**What.** `extract/rules/refs.py` follows §5.1 with these changes, each with tests: (a) RBI top-level keeps
its department — `RBI/FED/2015-16/1`, `RBI/DPSS/2015-16/1` and `RBI/2015-16/1` are three keys (F048; the
2026 fixture has `RBI/DOR/2026-27/472`). (b) SEBI keeps the form it was written in; §5.1 step 4's "insert
`/P/`" would turn `…/P/CIR/2023/131` into `…/P/CIR/P/2023/131`, and SEBI uses both `…/P/CIR/<y>/<n>` and
`…/CIR/P/<y>/<n>`; the path is matched lazily so the `/P` before `CIR` stays in the path. (c) `\#` is
escaped in `NPCI_REF`, because under `re.VERBOSE` a bare `*99#` starts a comment. (d) Every match in the
header region is the document's own identity — the top-level reference becomes `reference_number`, the
rest `reference_aliases` — and only later matches are citations (F046). (e) An RBI press release states its
number in the *footer* (`Press Release: 2026-2027/1174`, seen in all ten fixture items), so for
`doc_kind=press_release` only the last footer match not followed by `dated …` is its own. (f) An NPCI
citation with no FY stays in the short form and numbers lose leading zeros (F047). (g) A candidate whose FY
pair is impossible (`2025-30`) or beyond the current FY + 1 is rejected (§5.1 step 6). (h) RBI_PR accepts a
two-digit second year (`2026-27/1106`), which RBI uses in citations.

**Why.** Each is either a finding's recommendation or a defect that the fixture run or the table-driven
tests exposed. The own-reference result on the ten fixture circulars and ten press releases is 20 of 20.

### 2026-11-29 IST — D-099 · impl · Effective dates: two-phase classification, and three guards

**What.** `extract/rules/dates.py` collects every rule 1–4 match before classifying (F039): ≥ 2 distinct
dates or a phased phrase → `phased` at 0.60, otherwise the highest-priority single match wins. Beyond §5.2:
(a) the relative phrase is blanked before rule 1 searches, because "within three months **from the date of
this circular**" contains rule 1's own pattern and would have been read as *immediate*; (b) the numeric date
alternative refuses to match inside a reference number (`DOR.AML.REC.223/14.01.005/2026-27` has date-shaped
runs, and one became a `published_at` of year 2000 during testing); (c) reference numbers are blanked
before the header is searched for a date.

**Why.** (a)–(c) were bugs found by the tests, not by reading the spec. The 730 d / 1825 d window is
applied as §5.2 says, so an out-of-window date (a 2019 date in a 2026 circular) is `unknown`, not wrong.

### 2026-11-29 IST — D-100 · impl · Applies-to: two fallbacks the spec does not have, and three YAML aliases

**What.** (a) RBI's 2025-26 *Directions* have no `To,` line — the feed text is
`reference / department / date / addressee / Madam-Sir` — so when there is no `To,` block the addressee is
the lines between the last date or reference line and the salutation (rejected if any line ends in a full
stop, which makes it prose). (b) When there is still no block, the parenthesis of
`Reserve Bank of India (Payments Banks - …) … Directions` is the addressee, at 0.80. (c) A product name after
"All Members" (`Unified Payment Interface`) is context for the NPCI default, not a second addressee. (d)
`config/entity_types.yaml` gained `category-i authorised dealer banks`, `category-i authorised dealers` (AD_BANK)
and `rural co-operative banks` (STCB_DCCB); the code count is unchanged at 51. The `pg_trgm` step is a callback
the runner backs with `entity_types.trigram_code` (F052/F054: rules stay pure, SQL stays in the repo).

**Why.** Without (a)+(b), 13 of 22 fixture-derived RBI circulars had an `applies_to`; with them, 20 of 22
(91 %), against the Phase 1 target of 90 % — the two left are *All Eligible Market Participants* and *All
India Financial Institutions*, which are not in the §4.6 vocabulary and honestly stay unmapped. §4.6 says to
extend aliases as phrases appear; adding a new entity type would change the Phase 0 sync counts, so it was
not done.

### 2026-11-29 IST — D-101 · impl · Relevance: compilation, clamping, the SEBI gate

**What.** Terms compile as `(?<!\w)term(?!\w)` with each guard only on a side that is a word character
(F061), each distinct term counts once, and one clamp is applied after the sum (F062). A SEBI item that
misses `sebi_gate` has its scores capped at 0.20 and verticals `other`. `undecided` is any vertical score in
[0.25, 0.55] (F058), stored in `extraction_meta.verticals` for Phase 2. The department string is scanned like
any other text, so "Department of Payment and Settlement Systems" scores 0.4 from its own words *plus* the
0.5 hint.

**Why.** Findings F058/F061/F062 give the rules; the cap is ours — §5.5 says SEBI items "need a hit to leave
`other`" without saying what happens to the score, and a high score with vertical `other` would still reach
the digest's relevance filter. The double count of the department name is §4.8 applied literally ("over
title + first 4,000 chars + meant_for/department"); it is documented in a test rather than silently fixed.

### 2026-11-29 IST — D-102 · impl · Change type: default 0.30, title before master-document, three cues are weak

**What.** No cue → `new` at 0.30 (F049). A title cue (0.80) is checked first, then a master direction/
circular is `new` at 0.80, then body cues (0.60). `modifier_without_target` is raised by the rules runner
for any amendment/extension/withdrawal/clarification with no citation.

**Why.** §5.4 lists the master-document rule as row 5 but a "Master Direction – Amendment Directions" title is
an amendment, and a master direction's body says "revised" constantly. Known weak spot, left as the spec has
it: `repeal`/`rescind` anywhere in the first 1,500 characters makes a *new* Directions document a
`withdrawal` at 0.60 (seen on `RBI/DOR/2026-27/472`); Phase 2's merge lets the LLM override a 0.60.

### 2026-11-29 IST — D-103 · impl · The rules stage sets `needs_review` with a named reason

**What.** `needs_review=true` with `review_reason` of `effective_date_unknown` (an addressed fact document
whose date rules found nothing — §5.2 rule 7), `modifier_without_target` (§5.4) and `no_addressee_block`
(F059, regulator documents only). Several reasons are joined with `;`. Press releases are never flagged for
the first or third.

**Why.** The Phase 0 UI's "no date" pane is `needs_review ∧ effective_date IS NULL ∧ kind='unknown'`, so
without this it would be empty until Phase 2. The design says the LLM "also null" sets the flag; until the
LLM exists the rules cannot know whether it would have found one, so they raise it and Phase 2 clears it.
On the fixtures this flags about a third of circulars; that is the honest size of the gap, not noise.

### 2026-11-29 IST — D-104 · impl · A fetch-time `published_at` is revised once the header can be read

**What.** The driver fills a missing date with the fetch time at `published_at_confidence = 0.3` (F043); the
rules stage, only while that confidence is below 1.0, takes the first date in the header (reference numbers
blanked) and writes it at 0.8, with the old value in `extraction_meta.published_at.alt`.

**Why.** F043: the stub needs a date at insert time and the document cannot be read until parse. The draft
rows before the first date header on RBI's drafts page are the live case.

### 2026-11-29 IST — D-105 · impl · Citations: thresholds in `config/linking.yaml`, a watermark, and a strict fuzzy rule

**What.** `config/linking.yaml` is created now with the `citations` block (F055); it is loaded by
`config_loader.load_linking()` and falls back to the §6.1 numbers if absent. A `cites` edge is 0.95 on an
exact alias; a fuzzy one needs `pg_trgm` ≥ 0.9 **and** a cited date within ±3 days of the target's IST
publication date (0.85), and *without a cited date no fuzzy match is made*. A modifier gets its typed edge
to the most recent cited document of the **same issuer**. The incremental stage keeps
`pipeline_state['link.watermark'].citations` and reads every resolvable event changed since — including one
with no citations, because it may be the cited document that resolves someone else's pending reference.
`link resolve-pending` ignores the watermark.

**Why.** §6.1 states the fuzzy rule as an AND; reading it as "date optional" would let a one-character OCR
error link to the wrong circular. The watermark means the stage reads each event once; the unique
constraints make a replay harmless, and a test deletes the watermark to prove it. `pending_references` rows
are written, resolved and counted; `report-missing` (Phase 5) is not built.

### 2026-11-29 IST — D-106 · impl · API: envelope, 400s, `q` as a filter, search is FTS-only

**What.** `api/errors.py` installs the §7 envelope (`code`, `message`, `details`) for `/api/*`, maps
FastAPI's 422 to **400** (`invalid_parameter`), and leaves the HTML error pages alone. `q` on `/events` is
a plain full-text/reference filter that keeps date order (F037). `/search` is FTS only, ranked by
`ts_rank_cd`, and reports the full-text half of the RRF score, `1/(60+rank)`, with `matched: "fts"`. `since`/
`until` are IST calendar days converted to half-open UTC intervals by `ist.py` (F053). Unlike the UI's
default view, the API has no implicit exclusion of `other`.

**Why.** §7 says "400 invalid filter value" and "Errors: 404"; FastAPI's defaults are 422 and
`{"detail": …}`. Reporting `1/(60+rank)` now means Phase 3 adds the vector half to the same field instead
of changing its meaning. Threads, digests, sources, stats and the write endpoints are not in Phase 1.

### 2026-11-29 IST — D-107 · impl · Feature switches live in one `pipeline_state` row

**What.** `features.py` holds a registry (`key`, `label`, `description`, `default`) and
`is_enabled(session, key)`; the state is `pipeline_state['features'] = {key: bool}` holding only the
switches somebody flipped, merged with jsonb `||` so two flips never overwrite each other. Four switches
exist: `fetch`, `parse`, `extract_rules`, `link_citations`. Each stage function checks its own switch and,
when off, logs `<stage>.skipped` and returns a report with `skipped=True`; `pipeline tick` prints
`<stage>: skipped (switched off)`. CLI: `features list | enable <key> | disable <key>` (unknown key: exit 2).

**Why.** The owner asked for per-capability switches with no schema change. Storing only overrides means a
new feature added in a later phase is on by default without a migration. Sources keep their own `enabled`
flag, and `fetch <key>` refuses a disabled source by name, so the BSE terms-of-use block (V8) cannot be
bypassed from the command line.

### 2026-11-29 IST — D-108 · impl · The tick isolates stages and only writes its heartbeat if all of them finished

**What.** `pipeline.tick()` runs parse → rules → citations, each in its own transaction. A stage that raises
is recorded in the report and the stages after it still run; `pipeline.tick` in `pipeline_state` (what
`/health` reads) is written only if no stage raised. The CLI exits 1 on a failed tick.

**Why.** The stages are independent functions of database state (§2.2), so one crash should not freeze the
others; but a heartbeat written after a crash would make `/health` report a pipeline that is not working.

### 2026-11-29 IST — D-109 · impl · The scheduler runs on one worker thread, and a CronTrigger needs its zone passed

**What.** Jobs: one `fetch:<key>` per enabled RBI/SEBI source with an adapter, on
`OrTrigger(30-minute 08:00–21:30, hourly otherwise)`, plus `pipeline.tick` every `PIPELINE_TICK_MINUTES`.
The executor is a single-thread pool and the process shares one `PoliteClient`.

**Why.** `PoliteClient` is not thread-safe and its per-host spacing only holds if one client issues requests
one after another; APScheduler's default pool would have fired the four RBI jobs at the same minute in
parallel. **A defect this found:** APScheduler applies the scheduler's timezone only to triggers given as
*strings*; a `CronTrigger` instance resolves its own zone at construction and silently uses the machine's
(this machine is Asia/Tokyo), so a UTC container would fetch RBI 5½ hours off its hours. `fetch_trigger()`
now passes the zone explicitly and a test sets `TZ=America/Los_Angeles` to prove it.

### 2026-11-29 IST — D-110 · test · What is synthetic in the integration tests, and what "no new rows" means

**What.** The end-to-end test uses the saved live responses for the five *listings* and generates, in the
test, everything the fixtures do not hold: landing pages for index-only circulars, the draft PDFs (made with
PyMuPDF), and SEBI's landing pages. They are served from `httpx.MockTransport`; nothing touches a network.
"A second run creates zero new rows" is asserted over `events`, `raw_documents`, `event_links`,
`reference_aliases` and `pending_references`; `fetch_runs` is the run log and grows by exactly one row per
source per run, which the test also asserts.

**Why.** The selectors for those unfixtured pages are VERIFY items (V5, V6) that tonight's no-network rule
forbids resolving, so the tests must not pretend to know them. The synthetic pages deliberately cite
`RBI/2026-2027/269` and a press release we do not hold, which gives the Phase 1 DoD's "`cites` edges for ≥ 1
real cross-reference" (F055) a resolved and a pending case — the fixtures themselves contain no two
documents that cite each other.

### 2026-11-29 IST — D-111 · test · Four new invariant checks

**What.** `test_invariants.py` now also fails if: anything other than `parse/pdf.py` imports `pymupdf`/`fitz`
(and `pdf.py` must use `pymupdf`); an adapter imports the repo, the engine, `httpx`, a PDF library, the LLM
or opens a file; anything other than `parse/runner.py` calls `storage.delete`; or any module outside the
rules runner, the fetch driver/base and `db/` assigns `reference_number`, `reference_aliases`, `dedup_key`
or `content_hash` (checked on the AST, so reading them in the API does not trip it).

**Why.** §13.4-2, -4, -5 and the owner's PDF rule were conventions; a grep in review only catches them when
someone remembers to grep.

### 2026-11-29 IST — D-112 · impl · Language: seeded, Hindi-only drop, and the rest recorded

**What.** `parse/language.py` seeds `langdetect` at import (F070) and checks the Devanagari share first
(≥ 30 % of letters → `hi`). Only `hi` is dropped (events become `skipped`, `review_reason='non_english:hi'`,
the raw document is kept); another detected language is recorded in `raw_documents.language` and kept.
Text under 40 letters is not classified.

**Why.** §4.3 says "drops Hindi"; a false "not English" on a table-heavy English page would silently discard
a real regulation, and langdetect is unreliable on short or numeric text. The Hindi twins that exist are
exactly what the script check catches, and `skip_url_patterns` (`/hi/`, `/hindi/`) already stops most of them
before download.

---

## Phase 2 — NPCI, OCR, relevance, LLM extraction (2026-11-29, offline)

### 2026-11-29 IST — D-113 · impl · NPCI is built against synthetic pages, ships disabled, and a 401/403 is counted apart

**What.** `fetch/adapters/npci.py` registers one `NpciListAdapter` per NPCI key (all seven). It selects items
with `config.item_selector`, hashes the sorted hrefs, reads a date printed in the same list row, flags titles
containing "Addendum", and leaves the reference to the rules stage. Every NPCI source in `config/sources.yaml`
now has `enabled: false`. The only listing it is tested on is `tests/fixtures/npci_upi/synthetic/listing.html`,
written from §4.3's description, with a README line saying so. A 401/403 on a document is recorded in
`FetchReport.restricted` and logged; it is not an error, not a `partial` run and never a breaker failure.

**Why.** V7 is FAIL: NPCI answers 403 and the saved `listing.html` is an SPA shell with no circulars, so any
selector or date markup here is a guess and must not run against the live site. Documents never carried a
breaker key (D-095); the new part is that a members-only PDF no longer makes the run `partial`. The listing
hash is compared only with the latest `ok`/`skipped` run (`fetch.last_listing_hash`), because a `partial`
run has items that must be retried even if the page did not change. **Known limit:** a members-only
circular is retried only when the listing changes, since an unchanged listing is skipped.

### 2026-11-29 IST — D-114 · impl · An addendum cites its base circular and is not given the base's number

**What.** For NPCI, a title containing "Addendum" no longer yields an own reference from the title; the
OC number in it becomes a citation in the short form (`NPCI/UPI/OC-95`), which resolves through the base's
`kind='short'` alias and, because the change-type rule reads "addendum" as an amendment, gives a `cites` and an
`amends` edge. Every NPCI own reference now also stores its short form as an alias.

**Why.** §4.3: "Title contains `Addendum` → amendment, cited base OC becomes a `cites` + `amends` edge". Building
the addendum's own reference from "Addendum to OC 95" would have given two documents the same identity, and the
second would have been merged away as a duplicate (§5.0) — found when a test did exactly that.

### 2026-11-29 IST — D-115 · impl · OCR: injectable engine, rendering in `pdf.py`, a missing binary is a note

**What.** `parse/ocr.py`: `OcrEngine.image_to_text(png)`, `PdfOcr` (renders each scanned page at 300 dpi through
`parse/pdf.render_page_png`, at most 30 pages, counts the rest in `skipped_pages`) and `TesseractEngine`
(pytesseract, imported lazily). If the binary is missing it raises `OcrUnavailable`; the parse runner logs it,
keeps the native text, and stores `parse_error = "ocr_unavailable: …"` on a document that still parsed (a
non-fatal note). A scan with *no* native text and no OCR fails as before, but the message now names the
cause. `text_method` is `native` / `mixed` / `ocr`; `ocr_pages` counts the pages the engine read; a scan longer
than 30 pages keeps `parse_error = "ocr_truncated: …"`. OCR text replaces a page's native text only when it is
longer. The `ocr` feature switch turns it off.

**Why.** Tesseract is not installed here, so nothing OCR-related could be run for real; every test uses a fake
engine, and the real engine's only tested behaviour is that it fails politely. Rendering a page is PDF work,
so it lives in `parse/pdf.py` — the one module allowed to import `pymupdf` (invariant test). **Not verified:**
Tesseract's output quality on real RBI/NPCI scans, and the 200-character threshold.

### 2026-11-29 IST — D-116 · impl · Relevance wiring: three eligibility rules, an `irrelevant` exit, and a gate switch

**What.** `relevance.needs_llm` is F058/F059 as written: `score ≥ 0.3`, or any vertical in the 0.25–0.55 band, or a
regulator document whose `applies_to_confidence ≤ 0.40`. A `rules_done` event that fails it becomes `skipped`
with `review_reason='irrelevant'` and never costs a call. `passes_editorial_gate` (editorial/community items
need a gate term, else they are `skipped` with `editorial_gate` by the rules stage) and `is_digest_eligible`
(`≥ 0.5` and not only `other`) exist as pure functions. The `relevance_gate` switch off means: SEBI items are not
capped, the editorial gate passes, every event is sent to the model, and digest eligibility is true.

**Why.** §2.2 says irrelevant events end `skipped` and budget-stopped ones stay `rules_done`; the first has to
be a status so the event leaves the queue. Nothing consumes `is_digest_eligible` yet — the digest and Atom feed
are Phase 4 — so it is tested but not wired into a query; Phase 4 must use it rather than re-derive the 0.5.

### 2026-11-29 IST — D-117 · impl · The LLM stage: order, limits, failures, and what stops it

**What.** `extract/llm/runner.py`. Candidates are `rules_done` events plus `llm_done` events below
`EXTRACTION_VERSION` (re-extraction), ordered regulators → exchanges → rest, then relevance descending. The input is
the §5.6 metadata header (rules' provisional values, index `department`/`meant_for`) plus the head-and-tail text
window (`LLM_MAX_INPUT_CHARS`, 4,000-character tail). Every call goes through `Budget.check`, is logged in
`llm_calls` (failures too, tokens 0 when the client reported none), is validated with Pydantic, and gets one repair
retry with `Previous output failed validation: <error>` appended. Still invalid: the event stays `rules_done`,
`needs_review` with `llm_schema_invalid`, counted in `extraction_meta.llm_failures`; two failures take it out of
the queue until a person looks. Three provider errors in a row stop the run. A model call that comes back
without a price stops the stage after logging it.

**Why.** The failure counter is ours: §5.6 says the event "stays `rules_done`", which without a bound would
re-bill every tick. Excerpt-source events send the stored excerpt, not the body (F094). The stage is skipped with
a reason, not an error, when `LLM_MODEL` is empty — which is the state of every checkout until the owner
chooses a model — so `pipeline tick` stays green. No real model has been called by anything in this phase.

### 2026-11-29 IST — D-118 · impl · The merge follows the §5.6 table; these are the readings that were ours

**What.** `extract/llm/merge.py` is pure. Readings beyond the table: (a) "rules title-cue (0.80) / body-cue (0.60)"
is decided by the rules' own confidence, and the 0.30 default loses to an LLM at ≥ 0.50 (F049); (b) the
0.25–0.55 band is per vertical (F058): the LLM decides only the verticals whose rules score is in the band, and
only then does its `relevance_score` replace the rules'; (c) an LLM date wins only if it is valid (inside the
§5.2 window, or `not_applicable`/`unknown`/`phased`); (d) the review reasons the rules raised are cleared when the
merged result resolves them, and the model's own `needs_review` is appended as `llm:<reason>`; (e)
`mentions_companies` and `unrecognized_refs` live in `extraction_meta.llm`, because no column holds them.
`reference_number`/`reference_aliases` are never in the merge output (§13.4-4).

**Why.** Each is a place the table is silent. All are covered by `tests/unit/test_llm_merge.py`, including the
F058 worked case where the LLM cannot remove a vertical the rules scored at 0.9.

### 2026-11-29 IST — D-119 · impl · Budget: IST windows, caps-only prices, stop-and-alert

**What.** `extract/llm/budget.py`: the estimate is `(len(system)+len(user))/4` input tokens plus
`LLM_MAX_OUTPUT_TOKENS`, priced through `caps.estimate_usd`; `spent + estimate > cap` raises `BudgetExhausted`
for the IST day or month; an unpriced model raises `NoPricing`. The runner turns either into one `budget` alert
(`db/repo/alerts.py`, fingerprint `budget:-:<IST date>`) and exits with the events still `rules_done`.
`llm_calls.cost_usd` is NOT NULL, so an unknown cost is stored as 0 with `cost_source='none'`.

**Why.** §5.6. The estimate includes the whole vocabulary in the system prompt (about 1.5k tokens), so it is
larger than the document alone; it is deliberately an upper bound, which matters at a $0.50 daily cap. Two runs
on the same IST day raise one alert; 23:45 IST and 00:30 IST (the same UTC day) raise two (tested).

### 2026-11-29 IST — D-120 · impl · Evaluation: three stages, unmatched is not a failure, empty is not 100 %

**What.** `eval/gold.py` (JSONL, label export/import), `eval/metrics.py` (§11.2 table, per-issuer and overall,
applies-to expanded through the parent graph with exclusions applied plus micro P/R/F1, a failure list with the
`extraction_meta` source) and `regthreads eval run --stage rules|llm|final`. `rules` re-runs the rules on the
stored text; `llm` calls the model on gold items only and merges over a fresh rules result, writing nothing back;
`final` reads the event. A gold item whose hash is not in the database is *unmatched* and not scored. An empty
or missing gold file prints "The gold set is empty … nothing to evaluate" and exits 1; so does a set where
nothing matched. `scripts/label_gold.py export|import` is the §11.1 workflow.

**Why.** The brief: no real labels exist, so `tests/gold/gold_v1.jsonl` is an empty file with a README saying a
person must label it, and the harness is tested with `tests/fixtures/gold/synthetic_gold.jsonl`, which says it is
synthetic. A score over zero items is meaningless, and "100 %" would be a lie the owner might read as quality.

### 2026-11-29 IST — D-121 · impl · The tick is parse → rules → llm → citations; three new switches

**What.** `pipeline.tick` gains `extract_llm` between the rules and the citations (so the LLM's `references_out`
are linked in the same tick), plus `settings`, `llm_caller` and `llm_limit` (default 50 events per tick) for tests.
`StageReport` gained a `note`, so a stage can say *why* it did nothing ("LLM_MODEL is not set", "budget
exhausted"). Switches added: `ocr`, `llm_extraction`, `relevance_gate`, with plain-English descriptions for the
future Settings page.

**Why.** The 50-event limit means a backlog of 82 fixture events takes two ticks; "a second tick makes no new
calls" is true once the backlog is drained, and the idempotency test sets the limit above it rather than hiding
that.

### 2026-11-29 IST — D-122 · impl · SEBI's `pdf_url` is captured by the parse stage, from an unverified guess

**What.** `parse/html.find_pdf_link` takes the first `<a href=*.pdf>`, `<iframe|embed src>` or `<object data>` on a
landing page, including a viewer URL with `?file=<pdf>`; the parse runner stores it in `events.pdf_url` (when the
adapter did not set one) for sources with `config.capture_pdf_link: true`, which only `sebi_rss` has.

**Why.** An adapter may not read a document (§13.4-2), and the landing page is only downloaded by the driver, so
the parse stage is the first place its HTML exists. **V6 is still open:** no real SEBI landing page has been
seen, so whether the PDF is an `<a>`, an `<iframe>` or a `?file=` viewer is unknown; the function accepts all
three, and the tests use synthetic pages.

---

## Phase 3 — Linking and threads (2026-11-29, offline)

### 2026-11-29 IST — D-123 · spec · `merge_refused` is added to `alert_kind` by migration 0002, with an ADR

**What.** `alembic/versions/0002_alert_kind_merge_refused.py` runs `ALTER TYPE alert_kind ADD VALUE 'merge_refused'`
(its downgrade rebuilds the type). `AlertKind.MERGE_REFUSED` mirrors it in `db/models.py`. `0001_initial.py` is
untouched. `tests/integration/test_schema_matches_spec.py` now asserts "§3 plus exactly this addition"
(`DOCUMENTED_ENUM_ADDITIONS`), so any other enum drift still fails. `docs/adr/0001-alert-kind-merge-refused.md`
records the departure. `tests/conftest.py::db_engine` now brings the test database to `head` before the first
integration test, so a database that predates a migration does not fail for the wrong reason.

**Why.** D-070 / F001: §6.6 raises the alert but §3.1's enum cannot hold it, and F078 notes a refused merge is
otherwise recorded nowhere the backtest can read. **This is a schema change**: the database now has an enum
label the design document does not list, and `docs/SYSTEM_DESIGN.md` §3.1 should be amended to match.

### 2026-11-29 IST — D-124 · impl · The embedder is injectable, never downloads implicitly, and follows V13

**What.** `embed/model.py`: an `Embedder` protocol (`embed_documents`, `embed_query`), `FastEmbedder`, and
`load_embedder()`. `fastembed` is imported lazily; the model is constructed with `local_files_only=True`, and if it
is not on disk the loader logs why and returns `None`. Only `regthreads embed --download` passes
`allow_download=True`. The embed stage then skips with the note "embedding model not available" and the rest of
the tick runs. Per V13 the input is capped (title + summary, or the first 1,500 characters; the model truncates at
512 tokens anyway) and a *query* gets the bge retrieval instruction prefix while a *document* does not — applied
by us in `embed_query`, not by a library helper. Every test uses `tests/embed_helpers.FakeEmbedder`; a unit test
proves that importing the embed package does not import `fastembed`.

**Why.** There is no network tonight and the model is ~130 MB. **The real model has never run here**: its quality,
the cache path (`FASTEMBED_CACHE_PATH`) and the `local_files_only` behaviour against a real cache are unverified.

### 2026-11-29 IST — D-125 · impl · Hybrid search: RRF as F073 specifies it, a cosine floor, keyword fallback

**What.** `events.hybrid_search`: the full-text list (`ts_rank_cd`) and the vector list are 50 candidates each,
filters apply to both before ranking, ranks start at 1, a missing rank contributes nothing, and
`score = Σ 1/(60 + rank)`. Ties break on newest `published_at`, then highest id. `matched` is `fts`, `vector` or
`both`. **A vector candidate must have cosine ≥ 0.5**: nearest-neighbour search always returns something, and
without a floor an unrelated query would return fifty irrelevant events. `/api/v1/search` uses it; with no
embeddings, or no model, it is the keyword-only ranking it was in Phase 1 (`matched: "fts"`, `1/(60+rank)`). The UI
search (`api/pages.py`) adds the vector half's top 20 to its keyword matches through a new `EventFilter.q_ids`; its
layout and date ordering are unchanged, and with no embeddings it behaves exactly as before.

**Why.** §7 and F073. The 0.5 floor is ours and is not tuned: it needs the real model and the gold set. `/events?q=`
stays a plain full-text filter (F037).

### 2026-11-29 IST — D-126 · impl · Every linking number is in `config/linking.yaml`, validated; leaf attachment is per link type

**What.** `config/linking.yaml` gained `edges`, `pairing`, `similarity` and `threads` blocks; `config_loader.LinkingFile`
validates ranges, rejects unknown keys and requires `leaf_attach_min_confidence.default`. **F088:**
`threads.leaf_attach_min_confidence` is `{default: 0.45, discusses: 0.35, reports_on: 0.45}`, so community posts
(`discusses`, created at 0.35) can attach while editorial items still need 0.45; the second-thread threshold is
0.6 (`second_thread_min_confidence`).

**Why.** §6.1 says thresholds live in the file; §6.6 hardcoded 0.45 and §6.1 creates `discusses` at 0.35, so the two
together could never attach a community post. Per-type thresholds is the smallest change that keeps both numbers.

### 2026-11-29 IST — D-127 · impl · Thread root, survivor and roles are recomputed properties (F080, F082)

**What.** A thread's root is its earliest-published **addressed** fact member (circular, master direction/circular,
notification, draft), else the earliest fact member; ties on `published_at` break on the event id, everywhere.
`recompute(thread)` re-derives the root, the title (= the root's), every fact member's role and its attaching edge,
`member_count`, `issuers`, `verticals`, `first/last_event_at` and the status, on every membership change, and
writes only what differs. Exactly one member has role `root` and it is `threads.root_event_id` (asserted in the
integration tests). The merge survivor is the thread whose *root* sorts first.

**Why.** §6.6 as written makes the root whoever arrived first and the survivor "oldest by created_at", which depend
on ingestion order; F080/F082 and §6.7 both need order-independent answers, and a rebuild has to reproduce them.
A press release published before the circular it announces therefore does not root the thread (tested).

### 2026-11-29 IST — D-128 · impl · `current_effective_date` is an ordered fold; a withdrawal clears it

**What.** Over fact members ordered by `(published_at, id)`: a `withdrawal` clears `current_effective_date` and its
source id; a root/amendment/extension whose `effective_date_kind` is not `unknown`/`not_applicable` and which has a
date sets them; everything else is ignored (F071). So an extension overrides the root, a later amendment overrides
the extension, a withdrawal removes the date, and a later extension may set it again. The root's own
`effective_date` is never rewritten. `settled` = quiet for 90 days **and** (no date **or** date older than 90
days); the "no date" half is F071's fix for a thread that could never settle. `effective_date_history` in the API is
this fold's list of dates set (derived, not stored: F074/F079).

**Why.** The task's withdrawal rule: "a thread whose requirement was withdrawn must not keep advertising a dead
deadline" — the smallest correct rule is that the withdrawing document ends the date. A clarification or a
related document does not touch it, since it imposes nothing.

### 2026-11-29 IST — D-129 · impl · Merges: the cap is checked first, and a refusal is an alert, not a silent skip

**What.** `assign` for a fact event collects the threads of its strong-edge neighbours (and its own); more than one
means a merge: if `Σ member_count (+1)` exceeds `max_members` (60, config) the merge is **refused** — the event
stays in its own thread, or joins its highest-confidence neighbour's — and a `merge_refused` alert is raised, one
per day per set of threads (`alerts.raise_once(key=…)`); otherwise members move into the survivor with
`ON CONFLICT … keep the higher confidence` (F081), a `thread_merges` row records `via_link_id` and
`moved_event_ids` (F085), and the absorbed thread is deleted. Tests drive the refusal with a cap of 3 (the shipped
cap is asserted to be 60) rather than building 61 events.

**Why.** §6.6, with the audit detail F085 asks for so a split can be reasoned about from the log.

### 2026-11-29 IST — D-130 · impl · `rebuild` reconciles instead of recreating; `split` records the decision

**What.** `threads rebuild` finds components by union-find over strong edges in `(src published_at, src id, dst id,
link id)` order with the 60-member cap, picks each component's root by the F082 rule, and **reconciles** with the
existing threads in two passes: a component first keeps an existing thread that still has its root; otherwise it
takes an unclaimed existing thread it shares members with (most members first), else a new one. Thread ids,
summaries and permalinks survive; a second rebuild produces an identical `(thread, event, role, confidence)` and
`updated_at` snapshot (tested), and rebuilding from an empty `threads` table reproduces the incremental grouping.
`split` moves events into a new thread rooted on the earliest fact event among them and marks the edges that
crossed the split `evidence.suppressed = true`; `strong_edges` ignores suppressed edges, so neither the next tick
nor a rebuild re-merges it (F085). Deleting a link through the API rebuilds the affected threads.

**Why.** F084/F085/F077. Without suppression a split is undone by the very next tick, which makes `split` useless.
The second pass had to avoid reusing a thread another component already claimed — found when a test removed the
only link in a two-event thread and both events stayed together.

### 2026-11-29 IST — D-131 · impl · Leaves attach by full replace, at most two threads, never merge

**What.** A non-fact event reads its outgoing edges to threaded fact events, keeps those at or above the per-type
threshold, ranks threads by `(confidence desc, root published asc, thread id)`, attaches to the top one always and
the second only at ≥ 0.6, replacing all its memberships in one step (F081), with `events.thread_id` = the top one.
Role is `community` or `editorial`. A leaf with no qualifying edge has no thread. A leaf never roots a thread and
never joins two threads together (tested with a 0.9 edge to each).

### 2026-11-29 IST — D-132 · impl · The rest of the §6.1 edge catalogue, minus what needs company data or an LLM field

**What.** Created from resolved citations (`link/citations.py`): `supersedes` (0.90) when the document says "in
supersession of <ref>" (the rules stage now records `extraction_meta.supersedes`) or is a master direction/circular
(every reference it cites is its rescission list), to a document of the same issuer; `implements` (0.80, plus the
`cites`) when an NPCI document cites an RBI one; `reports_on` (0.65) instead of `cites` for a non-fact item. From
embeddings: `similar`, `reports_on` (0.45), `discusses` (0.35). From the same issuer within three days: `announces`
(0.85). **Not built:** `implements` from an LLM `mentions_issuers` (F057: the field is not in the §5.6 schema),
the "shares an issuer or company mention" clause of an embedding `reports_on` (needs Phase 4's company data), and
`company_response` (Phase 4). `events.supersedes_event_id` is still never written (F083): the `supersedes` edge is
the record.

**Why.** Each omission depends on data or a schema field that does not exist yet; none is silently approximated.

### 2026-11-29 IST — D-133 · impl · Pairing and similarity are watermarked and deterministic

**What.** `link/pairing.py` (press release ↔ same-issuer circular/master direction/notification/draft within ±3
days; score 1.0 if its reference is cited, else title Jaccard after stop words and issuer names; best ≥ 0.5; ties by
nearest in time then id) and `link/similarity.py` (20 neighbours within ±30 days; `similar` confidence linear on
cosine [0.80, 0.95] → [0.40, 0.60], stored older → newer; a pair already joined by *any* edge is skipped). Their
watermarks are fields of `pipeline_state['link.watermark']` (`pairing`, `similarity`); the thread stage's is
`pipeline_state['thread.watermark']`. A `similar` edge can never exceed 0.60, and `similar` is a weak type, so it
never merges a thread even if a person types a 0.99 one (tested).

### 2026-11-29 IST — D-134 · impl · Thread summaries: stale only, once a day, budgeted, light model

**What.** `extract/llm/thread_summary.py`: threads with `summary_stale`, no `ok` or `schema_invalid`
`thread_summary` call since 00:00 IST, multi-issuer threads first, through `Budget.check` and the light model
(`settings.light_model`), logged in `llm_calls` with `thread_id`. Only `summary` is written (version + 1, stale
cleared); `title` stays the root's. A failed (invalid) attempt counts as today's attempt so a bad model cannot be
re-billed every tick.

### 2026-11-29 IST — D-135 · impl · Thread and link endpoints; writes are refused without a key

**What.** `GET /api/v1/threads` (cursor on `(last_event_at, id)`, filters), `GET /api/v1/threads/{id}` (members with
role, confidence, `attached_via`, `sets_current_date`, and the derived `effective_date_history`),
`POST /api/v1/links` (201; an existing identical edge returns 200; 400/404 per §7; both events are re-threaded),
`DELETE /api/v1/links/{id}` (204; rebuilds the affected threads), `POST /api/v1/threads/{id}/split`. Writes depend on
`require_write_key`: `hmac.compare_digest` against `settings.require_api_key()`; a missing or wrong key is 401
`unauthorized`; with no key configured (or the shipped placeholder) it is 401 `api_key_not_configured` — refused, not
open.

### 2026-11-29 IST — D-136 · impl · The tick is parse → rules → llm → embed → citations → pairing → similarity → thread → summaries

**What.** `pipeline.tick` runs those nine stages (`embedder` is injectable); each skips on its switch. New switches:
`embeddings`, `similarity_links`, `announcement_pairing`, `threading`, `thread_summaries`. CLI: `embed [--download]`,
`link run`, `threads run|rebuild|split|backtest`. `threads backtest` is a report over the database only: multi-issuer
threads by month, unresolved citations, refused merges, threads over 20 members — the `thread_reviews`
confirmation (§11.4) is not built and the report says so.

### 2026-11-29 IST — D-137 · test · The UI thread page needed no change

**What.** An integration test builds a thread through the real stages (fetch → parse → rules → citations → thread on
the saved listings), gives it a root date and a later extension, and asserts `/threads/{id}` renders "Original
document", "Sets the current date" and "Moved from". `api/pages.py` was changed only for the search; the thread
page handled real data as it was. The tick is also asserted idempotent end to end: a second tick makes no new
rows, no new model call and changes no thread.

### 2026-11-29 IST — D-138 · spec · SYSTEM_DESIGN §3.1 now lists `merge_refused`

**What.** The `alert_kind` enum in §3.1 ends `'circuit_open','merge_refused'`, with a comment pointing at migration 0002
and ADR 0001; the schema test no longer carries a "documented addition" exemption and instead asserts the spec lists
the value while `0001_initial.py` (untouched) does not. Document and database now agree.

### 2026-11-29 IST — D-139 · design · Non-`full` sources are ingested in memory; the excerpt is the feed's own summary

**What.** For editorial, community and newsroom sources (retention `excerpt`/`metadata`) the driver fetches the
article, holds the bytes in memory for the keyword gate's second look and the light pass, and writes **no file**:
`storage_path` is NULL, `raw_documents.text` is the feed summary cut to 300 characters (`text_method = feed`), and
`events.excerpt` is the same. With no feed summary nothing is kept at all — an earlier draft fell back to the first
300 characters of the article, and the test that scans every column for a marker string caught it. This replaces the
spool-then-purge route of D-094 for these sources; `full` sources are unchanged. Reddit's `author` is never parsed.

### 2026-11-29 IST — D-140 · design · The keyword gate runs on title + feed summary before anything is stored

**What.** §5.5's `editorial_gate` is applied by the driver (it can read `keywords.yaml`; adapters cannot). A gated
item is counted in `FetchReport.gated` and never stored, so a second run sees it again and drops it again — gating
needs no state. With the `relevance_gate` switch off everything passes.

### 2026-11-29 IST — D-141 · design · Light extraction happens at fetch time and is stashed; the llm stage applies it

**What.** The body is only in memory during the fetch, so §5.8's call is made there (budgeted by `Budget.check`, logged
as purpose `extract_light`) and its answer is kept in `extraction_meta['light']`. The rules stage then runs as usual and
the llm stage *applies* the stash (no second call). If the model was off or the budget spent at fetch time, the llm
stage makes the call from the stored excerpt alone (F094). Within the rules' undecided band the model decides verticals
and relevance, outside it the rules win (F058); the summary is always the model's own words. Budget exhaustion keeps the
item and raises one `budget` alert.

### 2026-11-29 IST — D-142 · spec · `ExtractionResult` gained `mentions_issuers`

**What.** §6.1's `implements` and `reports_on` clauses need "the LLM's mentions of RBI/SEBI/NPCI/BSE". The full
extraction schema got a required `mentions_issuers` (prompt rule 11), stored in `extraction_meta['llm']`; the light
schema already had it. Identity fields are still never taken from model output: a mention only gates an edge.

### 2026-11-29 IST — D-143 · design · Exchange and company posts are "attachers" (resolves F098)

**What.** `company_response` is 0.55-0.75 but the thread merge threshold is 0.8, so a filing could never join a
thread by the strong-edge rule. Fact events from `exchange`/`company` sources are attachers: their edges are excluded
from strong-edge components, they attach to the thread of the document they respond to at the per-type leaf threshold
(`company_response` 0.55, best edge first), they never merge two threads, and with nothing to respond to they root a
thread of their own. `threads rebuild` handles components first and attachers after, and is stable on a second run.

### 2026-11-29 IST — D-144 · design · The company layer (§6.4)

**What.** `link/companies.py` matches `companies.name` and `aliases` with word boundaries over title + summary:
`mentioned` 0.9; a company only the model named is 0.7; a filing's `company_key` gives `filer` 1.0; an RBI press release
naming a watchlist company in a penalty or licence context also gets `affected` 0.9. Edges: `company_response` 0.75 from
a citation of a regulator document by a filing, 0.55 from embeddings (filer's `regulated_as` meets the document's
addressees with parents expanded, 45 days, cosine >= 0.75); `implements` 0.60 (NPCI document whose model mentions
include RBI, an RBI document in the prior 60 days, cosine >= 0.75). Editorial `reports_on` now also needs a shared
issuer mention or a shared company, otherwise two articles about "payments" would attach to every circular.

### 2026-11-29 IST — D-145 · design · The digest (§8.1)

**What.** One row per IST date (`digest_date` UNIQUE, `insert_once`), window = previous `window_end` to now (first run:
24 hours; an explicit past `--date`: the 24 hours ending at the digest hour), measured on `events.created_at`.
"Eligible" is relevance >= 0.5 and not only `other`. Delivery is per channel and gated three ways: the channel's
switch, whether it is configured, and `sent_*_at` — so a second run neither rebuilds nor re-sends, a channel switched on
later still catches up, "not configured" is a state and not a failure, and a send that raises records a `digest_failure`
alert but keeps the stored digest. Senders are injectable; no credentials exist here and nothing was sent.

### 2026-11-29 IST — D-146 · security · Everything external is escaped on its way into a digest

**What.** Titles, summaries, issuers and subreddit names pass `md_escape` (which now also turns `<` and `>` into
entities), and every link target passes `safe_url` (only `http(s)`, with whitespace, parentheses and quotes
percent-encoded, otherwise `#`). A hostile title in the tests (`<script>` plus a `javascript:` link) is inert in the
Markdown, the email HTML, the Telegram text and `/digests/{date}`. The tests found two gaps that were then fixed:
`<` was not escaped and the summaries were not escaped at all.

### 2026-11-29 IST — D-147 · design · Review, source-run and feature endpoints

**What.** `POST /events/{id}/review` (key required): every value is validated before any is written, a `reviews` row per
changed field, provenance `{source:'manual', reviewer, alt:[old]}`, status `reviewed` (so extraction stages never touch
it again), `needs_review` cleared unless the reviewer set it, and `promote_to_gold` writes a `gold_items` row from the
final values. `POST /sources/{key}/run` records the request in `pipeline_state` (one queued request per source) and
returns 202; the scheduler's 60-second poll performs it, so the API process never makes a network call.
`GET /features` and `PUT /features/{key}` (key required) are what the Settings page uses; they are the only way the
page changes anything.

### 2026-11-29 IST — D-148 · ui · Review and Settings send the key from a page field

**What.** `/review` and `/settings` are read-only without JavaScript. Saving needs `admin.js`, which sends the key typed
into the page as `X-API-Key`; it is never stored. When no key is configured on the server the pages say so in plain
words, disable the controls and name `API_KEY` as the fix. Sources are shown read-only on Settings, with a pointer to
`config/sources.yaml`, because some are off for a legal reason (BSE terms, Reddit's robots.txt) and a toggle would
invite switching them on from a phone.

### 2026-11-29 IST — D-149 · design · New switches, and what each one gates

**What.** `news_layer` and `community_layer` stop their fetches before any request; `company_layer` skips the §6.4
stage; `digest` stops the build; `digest_email` and `digest_telegram` each stop their own channel; `atom_feed` makes
`/feed.xml` a 404; `guided_tour` decides whether `index.html` loads `tour.js` and shows the tour buttons. Each has a
test, and a unit test asserts every registry key sits in exactly one Settings group.

### 2026-11-29 IST — D-150 · ops · New sources, schedule and tests

**What.** The tick gains `link_companies` (after citations); `pipeline.tick(with_digest=True)` also runs the digest
(the scheduler's tick does; the plain CLI tick does not, so tests stay independent of the clock), and an explicit
08:00 IST digest job plus a 60-second source-run poll are registered. Any *enabled* source with an adapter gets a fetch
job: the four editorial feeds now do; BSE, NPCI and every Reddit source stay `enabled: false`. BSE, Reddit and the
newsroom feed are exercised only on invented fixtures in `tests/fixtures/*/synthetic/` (each with a README saying so);
the four editorial fixtures are the real saved feeds. BSE field drift raises `FieldDrift` instead of producing empty
events. `sources discover-newsrooms` exists (it prints the RSS/Atom links a page advertises) and was never run; only
its HTML parsing is tested. The integration conftest now also truncates `digests`, `gold_items` and `alerts`, which
have no foreign key to `sources` and had been surviving between tests.

### 2026-11-29 IST — D-151 · fix · The budget warning and the exhausted alert have different fingerprints (resolves D-070's note)

**What.** `alerts` fingerprints are `kind:key:ist-date`. Budget alerts now carry a key: `warning` (health run, spend
at 80% of the daily cap), `exhausted` (a stage stopped at the cap, or the health run sees the cap spent) or
`no_pricing`. Before, both used `-`, so a warning at 80% suppressed the exhaustion alert for the rest of the day. A
test raises both on the same day and a third attempt on either is a no-op. `budget.alert_key(exc)` is the one place
that maps a stop to its key; the llm stage, the light pass and the thread-summary stage all use it.

### 2026-11-29 IST — D-152 · design · The hourly health run (§8.2)

**What.** `health/staleness.py` is pure: `business_hours_between` / `business_deadline` (Mon-Fri 09:00-19:00 IST,
holidays skipped) and `evaluate(SourceHealth, now, holidays) -> SourceStatus`, used by the run, `/api/v1/sources` and
the `/sources` page so the three cannot disagree. Regulators and exchanges use working hours, everything else wall
clock. `health/runner.py` raises, once per kind, source and IST date: `circuit_open` (breaker failures >= 5 or
`degraded_until` in the future; the trip itself alerts from the driver, the run re-alerts each IST day while open),
`fetch_error` (no good run for 3 cadences, or never a good one), `staleness`, `budget` (above), `parse_failure`
(events failed with `parse_failed`; same fingerprint as the parse stage's own alert, so one a day). A source that has
never run is not stale and a disabled one is never checked. It then delivers unsent alerts. `merge_refused` and
`digest_failure` are raised where they happen and delivered by the same path.

**Judgement calls.** (1) The 3x-cadence `fetch_error` rule is the spec's, applied literally; sources whose real schedule
is slower overnight than their cadence (NPCI: hourly cadence, three-hourly at night) could alert falsely at night, and
the first live week will show whether it needs a floor. (2) Alerts carry only `sent_at`, so delivery is "sent once any
channel took it": a failed channel is retried next hour only while no other channel delivered. (3) An alert about a
failed alert is never raised, to avoid a loop. (4) Alerts are not auto-resolved (`resolved_at` stays NULL): nothing reads
it yet.

### 2026-11-29 IST — D-153 · config · `config/holidays.yaml` ships empty

**What.** `holidays: {2026: []}` with a comment that the real RBI list is an owner item (V15) and that nothing was
invented. `load_holidays()` validates `{year: [dates]}` and that every date falls in its year; a missing file means no
holidays. An empty list is correct for staleness; it only counts public holidays as working days (tested).

### 2026-11-29 IST — D-154 · impl · §2.5 failure semantics, where each lives

**What.** Five consecutive fetch errors open the breaker (existing, D-042) and the driver now raises one
`circuit_open` alert at the run that trips it; later runs return `degraded` without a request (tested: five failing runs,
one alert, no request on the sixth). A parse is attempted three times (counter on `raw_documents`, F038), then the events
are `failed` with reason `parse_failed` and one `parse_failure` alert a day (tested). Schema-invalid output after the
repair retry leaves the event `rules_done` and flagged, and budget exhaustion is a clean stop with one alert: both were
built and tested in Phase 2 and are referenced, not duplicated, in `test_phase5.py`.

### 2026-11-29 IST — D-155 · impl · `PoliteClient.post`

**What.** The RBI circular index archive is an ASP.NET postback (source-notes V3), so the backfill needs a form POST.
`get` and `post` are thin wrappers over `request(method, ...)`; robots.txt, spacing, retries, the size cap and the
breaker are the GET path's. A POST with an allow-list is refused (redirects cannot be re-sent safely); no source uses an
allow-list. Adapters still do I/O only through the client.

### 2026-11-29 IST — D-156 · design · Refused merges and thread confirmations need no new table

**What.** *Refused merges:* a refused merge is a `thread_merges` row with `reason.refused = true` (D-070's suggestion),
written once per (survivor, absorbed) pair from both the incremental assignment and `threads rebuild`;
`merges_for` excludes them, and the backtest counts them instead of counting alerts. *`thread_reviews`:* §11.4 says "a
`confirmed_at` column in a small `thread_reviews` table". The need is a few dozen confirmations read only by the
backtest, so they are kept in `pipeline_state['thread.reviews']` as `{thread_id: confirmed_at}` (no migration, no ADR),
written by `regthreads threads confirm <id>` and `POST /api/v1/threads/{id}/confirm` (key required). The backtest prints
each multi-issuer thread as confirmed or UNCONFIRMED, a count per month, and "months with at least one confirmed
cross-regulator thread: N of M". There is no UI button for it. If thread confirmations ever need reviewer names or
history, that is the moment for a table.

### 2026-11-29 IST — D-157 · design · Backfill tooling (never run)

**What.** `fetch/archive.py`: `postback_form` (every hidden field back, `hdnYear` = year, `hdnMonth` = 0, the hidden
submit button) and `RbiCircularIndexArchiveAdapter` (GET the index, then one POST per year, deduplicated). The
form is built from the saved real page; whether the server accepts a reused viewstate is unverified. SEBI and NPCI have
no verified archive (NPCI answers 403, V7), so no URL was guessed: `backfill` of those is a normal fetch of the
listing they serve and `--year` is refused for them. `fetch/backfill.py` runs the ordinary driver, so deduplication,
retention and politeness are the live path's and a repeat creates nothing. `extract/llm/batch.py`: the `BatchBackend`
interface, the `sequential` backend (the normal extraction stage, oldest first, throttled to `LLM_BACKFILL_RPM`, under
the budget, with `--daily-budget` applied to a copy of the settings for that run only) and `vertex`/`anthropic` stubs
that raise `NotVerified` with instructions (§5.6 VERIFY). Each submit leaves an `llm_batches` row. CLI: `backfill`,
`extract batch-submit`, `extract batch-poll`, `scripts/backfill.sh`. The `backfill` switch is **off by default** and
the only registry switch that is; the CLI refuses without it.

### 2026-11-29 IST — D-158 · ops · Prune and the evaluation commands

**What.** `prune` deletes `fetch_runs` older than 90 days except each source's newest run, newest run with HTTP
validators and newest good run with a listing hash (the three things the next fetch reads: deleting them would turn every
source's next fetch unconditional). It never touches raw documents, so gold-pinned ones are safe by construction
(tested). Nightly 03:30 IST, `regthreads prune`, switch `prune`. `eval freshness --days N` is §11.3 (p50/p95/max, count
over 6 h, PASS/FAIL, exit 1 on fail or an empty window, which is reported as "not a pass"); `threads backtest` gained
confirmed counts and refused-merge rows (D-156).

### 2026-11-29 IST — D-159 · docs · ADR numbering, CI, runbook

**What.** BLUEPRINT §9 names ADRs 0001-0004 (postgres single store, rules before LLM, threads on strong edges,
retention), but `0001` was already the `merge_refused` ADR, so they are `0002`-`0005`. CI already ran ruff, mypy and
pytest against the Postgres service (which migrates to head in `conftest`); it now also upgrades, downgrades to base and
upgrades again explicitly. `docs/runbook.md` and the README quickstart were written from the code only.

### 2026-11-29 IST — D-160 · test · Integration cleanup covers every table the pipeline writes

**What.** The truncation in `tests/integration/conftest.py` cascaded from `sources`, but `digests`, `gold_items`,
`alerts`, `llm_calls` and `llm_batches` have no foreign key to it and `pipeline_state` keys were listed by hand. Leftover
rows made budget and alert tests depend on test order. All are now cleared, plus the `source.run_requests` and
`thread.reviews` keys.

### 2026-11-29 IST — D-161 · impl · New switches

**What.** `health_checks` (the hourly run), `alerts_email`, `alerts_telegram` (each channel separately), `prune`, and
`backfill` (default off). Each has a test that turns it off and sees the part skip; the Settings page shows them in a new
"Keeping watch" group (backfill under "Collecting", the alert channels under "Telling you about it"). Health is its own
`:05` job; the tick only runs it with `with_health` / `pipeline tick --health`.

### 2026-11-29 IST — D-162 · fix · The digest remembers what it has shown, in `pipeline_state`

**What.** A document that was still being read (or not yet threaded) when a digest closed used to be filtered out of
that digest and then fall before the next window, so it was never shown; with `threading` off no official circular
appeared at all. Now a digest selects eligible events created in `[previous window end - 3 days, now)` that no earlier
digest has shown, and official documents with no thread are listed in their own section ("Other official documents").
"Already shown" is `pipeline_state['digest.included']` (`{event_id: ist_date}`, entries older than 30 days dropped),
written by the repo layer when a digest is *stored*, not by a dry run. **Why not on the event:** writing an event moves
`updated_at`, which makes the link, similarity and embed stages revisit it, and a column on `digests` would be a schema
change. The first digest still covers 24 hours only.

### 2026-11-29 IST — D-163 · security · The digest's Markdown cannot be turned into markup

**What.** `md_escape` collapses every whitespace run (so no heading, list or paragraph can start inside a field), escapes
`{ } # !` as well as `[ ] \ ` * _`, entity-encodes `< >`, and escapes a leading `-`, `+` or `1.`. `body_html` no longer
uses the Markdown `extra` bundle (attr_list turned `{: onclick=... }` into attributes; it also brings tables and fenced
code): core Markdown and `sane_lists` only. Every external field in `digest.md.j2` now goes through `md` (issuers
and labels, sentiment, role, stale source names) and every URL through `url`. Tests render a hostile value in every field
and assert that no tag outside a small allowlist and no attribute appears.

### 2026-11-29 IST — D-164 · security · No bot token in logs; Telegram gets plain text, sent resumably

**What.** `httpx`/`httpcore` loggers are held at WARNING, a processor after `format_exc_info` blanks
`bot<digits>:<secret>` (and a bare id:secret) in any string value including tracebacks, and send failures log the
exception type and HTTP status instead of `str(exc)`. Telegram messages are plain text (no `parse_mode`): legacy Markdown
rejects an unescaped `_` (`COMPANY_RESPONSE`, source keys), which would have made every run fail and re-send. The digest
is converted by `plain_text`, split to 4,000 characters and sent a part at a time; the number of parts delivered is kept
in `pipeline_state['digest.telegram.<date>']` and committed after each part, so a failure on part 3 resumes at part 3.
Alerts are plain text and cut to one message. Pending alerts are now delivered even when `health_checks` is off.

### 2026-11-29 IST — D-165 · fix · A failed model call is charged its estimate

**What.** A call that failed without a usage report (provider error, non-JSON answer) used to be logged at $0, so the
daily cap undercounted anything billed. It is now logged at the pre-call estimate with `cost_source = 'estimate'`
(`llm_calls.cost_source` is free text). This errs towards stopping early: a pure connection failure is also charged.

### 2026-11-29 IST — D-166 · fix · Re-extraction compares the model with the rules, not with itself

**What.** The rules stage stores `extraction_meta['rules_values']` (every field the merge compares, with its confidence,
plus the vertical scores); `rules_state()` reads it, falling back to the columns for rows from before it existed. The
merge also keeps `scores` in `meta['verticals']`. Before, after an `EXTRACTION_VERSION` bump the previous model answer
looked like trusted rules output (confidence >= 0.85) and could never be corrected, and the scores that decide the
undecided band had been overwritten.

### 2026-11-29 IST — D-167 · fix · Threads follow their members' fields

**What.** `threads.recompute_for_event` runs after a review and after an LLM extraction of a threaded fact event, and
`threads.refresh_open` (job `thread_refresh`, 03:45 IST) re-derives every open thread so `settled`, which depends on the
calendar, is re-evaluated. Light (non-fact) items do not affect a thread's date and are not hooked.

### 2026-11-29 IST — D-168 · fix · A processed duplicate always survives the identity re-key

**What.** In `apply_identity`, a row already past the rules stage (anything but `pending`) survives whatever the ages;
two unprocessed rows keep the older. The old rule could delete a newer row that was a thread's root and fail on the
foreign key. One earlier test that asserted the old direction was rewritten to say so.

### 2026-11-29 IST — D-169 · fix · Extraction rules and the Reddit tail

**What.** Exclusion clauses (`excluding`, `except`, `other than`, with or without "but") are found anywhere inside a
parenthesis and outside one; what precedes them stays addressed. "N months/days/weeks from the date of issue" and
"after N months of its issue" are relative dates (0.70) like "within ..."; the relative reading is tried before the
immediate one. Reddit's "submitted by /u/NAME [link] [comments]" tail and any `u/handle` are removed before the excerpt
is made and before the model is shown the post; the synthetic fixture now has the real shape.

### 2026-11-29 IST — D-170 · ui · The review page

**What.** The form no longer reuses the popover's sticky footer (`.form-actions`, normal flow). "Who it applies to" is a
`<details>` checklist by label, grouped by regulator like the company picker and pre-ticked; the script sends the codes
only if the selection changed. "To check" is in the top bar with its own highlight (Settings no longer lights up). Review
now answers 409 for an event that has not been extracted.
