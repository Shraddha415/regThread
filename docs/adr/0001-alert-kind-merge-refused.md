# ADR 0001 - add `merge_refused` to `alert_kind`

Status: accepted, 2026-11-29 (Phase 3). Departs from the §3 DDL.

## Context

SYSTEM_DESIGN §6.6 says that when merging threads would exceed 60 members "keep separate, alert
`merge_refused`". §3.1 defines `alert_kind` as `staleness, fetch_error, parse_failure, budget,
digest_failure, circuit_open`. An alert of the §6.6 kind cannot be inserted (finding F001, decision D-070).
F078 adds that a refused merge is otherwise recorded nowhere the backtest (§11.4) can read.

## Decision

Add one label, `merge_refused`, with migration `alembic/versions/0002_alert_kind_merge_refused.py`
(`ALTER TYPE alert_kind ADD VALUE`). `0001_initial.py` is not edited, so it still equals §3 verbatim.
`db/models.py` (`AlertKind.MERGE_REFUSED`) mirrors it, and the schema tests now assert "§3 plus exactly this
documented addition" (`DOCUMENTED_ENUM_ADDITIONS` in `tests/integration/test_schema_matches_spec.py`), so any
*other* drift still fails.

## Consequences

- The database has one enum label the design document does not list. SYSTEM_DESIGN §3.1 should be amended
  to include it; until then this ADR is the record.
- The migration is additive and safe to run on a populated database. The downgrade rebuilds the type and
  deletes `merge_refused` alerts.

## Update (Phase 4, D-138)

SYSTEM_DESIGN §3.1 now lists `merge_refused`, so the spec and the database agree; the schema test asserts the
document lists it while `0001_initial.py` still does not.
