"""Feature-switch state (owner's request): one `pipeline_state` row, key ``features``.

The value is ``{feature_key: bool}`` holding only the switches somebody has flipped; anything absent
falls back to the registry default in `regthreads/features.py`. No schema change.
"""

from __future__ import annotations

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from regthreads.db.models import PipelineState
from regthreads.db.repo import pipeline_state

FEATURES_KEY = "features"


def overrides(session: Session) -> dict[str, bool]:
    value = pipeline_state.get(session, FEATURES_KEY) or {}
    return {k: bool(v) for k, v in value.items()}


def set_override(session: Session, key: str, enabled: bool) -> None:
    """Merge one switch into the stored object atomically (jsonb ``||``), so two flips never lose one."""
    stmt = insert(PipelineState).values(key=FEATURES_KEY, value={key: enabled})
    session.execute(
        stmt.on_conflict_do_update(
            index_elements=[PipelineState.key],
            set_={"value": PipelineState.value.op("||")(stmt.excluded.value), "updated_at": stmt.excluded.updated_at},
        )
    )
