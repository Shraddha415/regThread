"""Appendix A V13: the embedding model's dimension must match the column the DDL declares.

Offline: `list_supported_models()` reads bundled metadata and downloads nothing, so this runs under
§13.4-9. It is a unit test rather than a note in a document because the two numbers are declared in
different files and nothing else would notice them diverging.
"""

from __future__ import annotations

import re
from pathlib import Path

from fastembed import TextEmbedding

from regthreads.settings import Settings

EXPECTED_DIM = 384


def model_metadata(name: str) -> dict[str, object]:
    for entry in TextEmbedding.list_supported_models():
        if entry.get("model") == name:
            return dict(entry)
    raise AssertionError(f"{name} is not in fastembed's supported-model list")


def test_the_configured_model_is_supported_by_fastembed() -> None:
    name = Settings(_env_file=None).embed_model  # type: ignore[call-arg]
    assert model_metadata(name)["dim"] == EXPECTED_DIM


def test_the_ddl_column_width_matches_the_model() -> None:
    """§3.2 declares `embedding vector(384)`; a model change must not silently leave it behind."""
    ddl = (Path(__file__).resolve().parents[2] / "docs" / "SYSTEM_DESIGN.md").read_text()
    match = re.search(r"embedding\s+vector\((\d+)\)", ddl)
    assert match, "could not find the embedding column in §3.2"
    assert int(match.group(1)) == EXPECTED_DIM


def test_the_env_example_ships_the_same_model(repo_root: Path) -> None:
    settings = Settings(_env_file=repo_root / ".env.example")  # type: ignore[call-arg]
    assert settings.embed_model == "BAAI/bge-small-en-v1.5"
