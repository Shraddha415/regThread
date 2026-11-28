"""The raw-bytes spool under ``DATA_DIR/raw`` (§4.1: "bytes to `data/raw/`").

Every download is written here so the parse stage can read it later; `raw_documents.storage_path` holds
the path **relative to** ``DATA_DIR``. Whether the bytes *stay* is decided by the parse runner, which
deletes the file and clears the column for any source whose retention is not `full` (§13.4-5).
"""

from __future__ import annotations

from pathlib import Path

_EXT = {"application/pdf": "pdf", "text/html": "html", "application/xhtml+xml": "html", "text/xml": "xml"}


def extension_for(mime: str | None) -> str:
    return _EXT.get((mime or "").lower(), "bin")


def relative_path(content_hash: str, mime: str | None) -> str:
    return f"raw/{content_hash[:2]}/{content_hash}.{extension_for(mime)}"


def write(data_dir: Path, content_hash: str, mime: str | None, content: bytes) -> str:
    rel = relative_path(content_hash, mime)
    target = data_dir / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():  # content-addressed: the same hash is the same bytes
        tmp = target.with_suffix(target.suffix + ".part")
        tmp.write_bytes(content)
        tmp.replace(target)
    return rel


def read(data_dir: Path, rel: str) -> bytes:
    return (data_dir / rel).read_bytes()


def delete(data_dir: Path, rel: str) -> None:
    (data_dir / rel).unlink(missing_ok=True)
