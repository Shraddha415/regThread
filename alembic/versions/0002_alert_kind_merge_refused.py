"""0002 - add 'merge_refused' to alert_kind (the one documented departure from the §3 DDL).

Revision ID: 0002_merge_refused
Revises: 0001_initial
Create Date: 2026-11-29

§6.6 says a thread merge that would exceed 60 members is refused and an alert `merge_refused` is raised, but
§3.1's `alert_kind` enum has no such value, so the INSERT would fail (finding F001 / decision D-070). This
migration adds exactly that label and nothing else; see docs/adr/0001-alert-kind-merge-refused.md.
`0001_initial.py` is untouched.
"""

from __future__ import annotations

from alembic import op

revision = "0002_merge_refused"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # An enum value cannot be added inside a transaction block on every PostgreSQL version.
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE alert_kind ADD VALUE IF NOT EXISTS 'merge_refused'")


def downgrade() -> None:
    # PostgreSQL cannot drop an enum label, so the type is rebuilt without it.
    op.execute("DELETE FROM alerts WHERE kind = 'merge_refused'")
    op.execute("ALTER TYPE alert_kind RENAME TO alert_kind_old")
    op.execute(
        "CREATE TYPE alert_kind AS ENUM "
        "('staleness','fetch_error','parse_failure','budget','digest_failure','circuit_open')"
    )
    op.execute("ALTER TABLE alerts ALTER COLUMN kind TYPE alert_kind USING kind::text::alert_kind")
    op.execute("DROP TYPE alert_kind_old")
