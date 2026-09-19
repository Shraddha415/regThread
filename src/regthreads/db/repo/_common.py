"""Shared helpers for the repository layer."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import Boolean, ColumnElement, literal_column

#: PostgreSQL sets `xmax` to 0 on a freshly inserted tuple and to the locking transaction id when
#: `ON CONFLICT` turned the insert into an update — the standard way to tell the two apart in one pass.
WAS_INSERTED: ColumnElement[bool] = literal_column("xmax = 0", Boolean).label("inserted")


@dataclass(frozen=True)
class SyncResult:
    """How many rows a sync created versus changed. Used by the CLI and by the idempotency test."""

    inserted: int
    updated: int

    @property
    def total(self) -> int:
        return self.inserted + self.updated
