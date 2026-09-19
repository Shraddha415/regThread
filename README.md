# RegThreads

Indian fintech regulatory-change monitor for **payments** and **lending**. Fetches RBI, NPCI, SEBI, BSE
watchlist filings, editorial and community sources; normalises them into one `events` schema; extracts
identity, effective dates and applicability with rules first and an LLM only for the gaps; links related
items into story threads; and ships a daily digest, an Atom feed and a searchable archive.

```bash
uv sync --all-extras                 # install
cp .env.example .env                 # fill API_KEY, CONTACT_EMAIL, VERTEXAI_*, LLM_MODEL
docker compose up -d postgres        # database
uv run regthreads db upgrade         # migrations
uv run regthreads sources sync       # config/*.yaml -> DB
uv run regthreads sources probe --all   # resolve VERIFY items, save fixtures
uv run regthreads llm probe          # one structured call through LiteLLM
uv run regthreads serve              # API + UI on :8000
```

Design: [`docs/SYSTEM_DESIGN.md`](docs/SYSTEM_DESIGN.md) (§2–§8) · plan and scope:
[`docs/BLUEPRINT.md`](docs/BLUEPRINT.md) (§0–§1, §9–§13) · working agreement: [`CLAUDE.md`](CLAUDE.md) ·
decisions: [`decision.md`](decision.md) · background reading: [`learn.md`](learn.md).
