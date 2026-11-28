# ADR 0002 - PostgreSQL is the only store

Status: accepted (Phase 0). Numbered 0002 because 0001 was taken by the `merge_refused` ADR; BLUEPRINT §9 lists the
four below as 0001-0004.

## Context

The system needs relational data (events, sources, threads, edges), full-text search, vector similarity and a job
state (watermarks, feature switches, the run-request queue). At the design point (NFR-2: a few hundred items a day)
one machine is ample.

## Decision

Everything lives in one PostgreSQL 16 database with the `pgvector` extension: `tsvector` for keyword search,
`vector(384)` for embeddings, `jsonb` for per-source config and extraction provenance, and a small `pipeline_state`
table for watermarks and switches. No Redis, no search server, no queue broker. Raw document bytes are files under
`DATA_DIR`, referenced by path, and only for sources whose retention is `full`.

## Consequences

- One backup, one migration history (`alembic/`), one thing to run. Hybrid search is a single SQL query.
- The scheduler and API coordinate through the database (for example `POST /sources/{key}/run` only records a
  request that the scheduler's 60-second poll performs).
- If the volume grew by two orders of magnitude, vector search or full-text would be the first thing to move out.
