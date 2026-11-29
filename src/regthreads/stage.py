"""What a pipeline stage hands back, so `pipeline tick` can say which stages ran (§2.2)."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class StageReport:
    stage: str
    #: True when the stage's feature switch (`features.py`) was off: it logged and did nothing.
    skipped: bool = False
    counts: dict[str, int] = field(default_factory=dict)
    #: Why a stage did nothing when it was not the switch (no model configured, budget exhausted).
    note: str | None = None

    @property
    def ran(self) -> bool:
        return not self.skipped

    def summary(self) -> str:
        if self.skipped:
            return f"{self.stage}: skipped ({self.note or 'switched off'})"
        body = ", ".join(f"{k}={v}" for k, v in self.counts.items()) or "nothing to do"
        return f"{self.stage}: {body}" + (f" [{self.note}]" if self.note else "")
