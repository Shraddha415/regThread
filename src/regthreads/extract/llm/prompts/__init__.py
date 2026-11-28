"""The prompt files (§5.6-§5.8), loaded from disk."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

HERE = Path(__file__).parent


@lru_cache(maxsize=8)
def load(name: str) -> str:
    return (HERE / f"{name}.md").read_text(encoding="utf-8")


def extract_system(vocabulary: list[tuple[str, str]]) -> str:
    """§5.6's system prompt with the applies-to vocabulary filled in as ``CODE — label`` lines."""
    lines = "\n".join(f"{code} — {label}" for code, label in vocabulary)
    return load("extract_system").replace("{vocabulary}", lines)
