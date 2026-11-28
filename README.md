# RegThreads

Indian fintech regulatory-change monitor for **payments** and **lending**. Fetches RBI, NPCI, SEBI, BSE
watchlist filings, editorial and community sources; normalises them into one `events` schema; extracts
identity, effective dates and applicability with rules first and an LLM only for the gaps; links related
items into story threads; and ships a daily digest, an Atom feed and a searchable archive.

**Status.** Every phase is code-complete and tested offline (about 1,700 tests). Nothing has run against the real
world yet: see "Current phase" in [`CLAUDE.md`](CLAUDE.md) for exactly what that means and what is blocked on the
owner.

## Quickstart

```bash
uv sync --all-extras                    # Python 3.12 + dependencies
cp .env.example .env                    # then fill in the lines below
docker compose up -d postgres           # PostgreSQL 16 + pgvector
uv run regthreads db upgrade            # migrations (0001 = the §3 schema, 0002 adds merge_refused)
uv run regthreads sources sync          # config/*.yaml -> database
uv run regthreads serve                 # API + UI on http://localhost:8000
```

What `.env` needs (everything else has a safe default):

| Setting | Why |
|---|---|
| `CONTACT_EMAIL` | goes in the User-Agent of every request; fetching refuses to run without a real address |
| `API_KEY` | a long random value; without it every write (Settings toggles, Review, thread edits) is refused |
| `LLM_MODEL`, `VERTEXAI_*` or a provider key | the LLM stage skips cleanly without them; rules still run |
| `SMTP_*`, `TELEGRAM_*`, `DIGEST_EMAIL_TO` | optional; the digest and alerts are only stored and shown on the site without them |

First live run, in order (none of this has been done yet):

```bash
uv run regthreads sources probe --all      # confirm the VERIFY items, save fixtures
uv run regthreads llm probe                # one structured call: auth, JSON mode, price source
uv run regthreads fetch rbi_notifications
uv run regthreads embed --download         # one-time ~130 MB model download
uv run regthreads pipeline tick            # parse -> rules -> llm -> embed -> link -> thread
uv run regthreads digest --dry-run
```

Day to day, `docker compose up -d` runs `postgres`, `api` and `scheduler`; the scheduler does the fetching, the
pipeline tick, the 08:00 IST digest, hourly health checks and the nightly prune. `regthreads --help` lists every
command. Everything a switch controls is on the **Settings** page (or `regthreads features list`).

Checks before any commit: `uv run ruff check . && uv run mypy src && uv run pytest -q` (integration tests need
PostgreSQL; set `DATABASE_URL` to a throwaway database).

## Where things are

- [`docs/runbook.md`](docs/runbook.md) - operating it: add a source, rotate the key, fix a bad merge, re-extract,
  run a backfill, handle a failing source, what every switch does
- [`docs/SYSTEM_DESIGN.md`](docs/SYSTEM_DESIGN.md) (§2-§8) - how it works
- [`docs/BLUEPRINT.md`](docs/BLUEPRINT.md) (§0-§1, §9-§13) - what was built and in what order
- [`docs/source-notes.md`](docs/source-notes.md) - what the probe found for each source
- [`docs/adr/`](docs/adr) - the decisions that are not obvious from the code
- [`decision.md`](decision.md) - every decision taken while building, dated · [`CLAUDE.md`](CLAUDE.md) - working
  agreement and the truthful current state · [`learn.md`](learn.md) - background reading
