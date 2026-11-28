"""The embedding model (BAAI/bge-small-en-v1.5, 384-d; Appendix A V13).

Two facts from V13 are followed here:

* the model **truncates at 512 tokens**, so the text sent is capped (`MAX_CHARS`, §6.5's 1,500 characters);
* it is **asymmetric**: a *query* gets the retrieval instruction prefix, a *document* does not. The prefix is
  applied by us, explicitly, rather than trusting a library helper, so a fake embedder in a test and the
  real one see the same contract (`embed_query` vs `embed_documents`).

fastembed downloads the model (~130 MB) on first use. Nothing here does that implicitly: :func:`load_embedder`
constructs the model with ``local_files_only=True`` and returns ``None`` (logged) if it is not already on disk;
only ``embed --download`` passes ``allow_download=True``. `fastembed` is imported lazily, so importing this
module (and running the test suite) never touches it.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Protocol

from regthreads.logging import get_logger
from regthreads.settings import Settings, get_settings

log = get_logger(__name__)

DIMENSION = 384
#: The bge retrieval instruction, prepended to queries only.
QUERY_PREFIX = "Represent this sentence for searching relevant passages: "
#: §6.5: embedding text is title + summary, or the first 1,500 characters of the text.
MAX_CHARS = 1500


class EmbedderUnavailable(RuntimeError):
    """The model cannot be used here (not downloaded, not installed)."""


class Embedder(Protocol):
    name: str
    dim: int

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...

    def embed_query(self, query: str) -> list[float]: ...


class FastEmbedder:
    def __init__(self, model_name: str, cache_dir: str, *, allow_download: bool = False) -> None:
        self.name = model_name
        self.dim = DIMENSION
        try:
            from fastembed import TextEmbedding

            kwargs: dict[str, Any] = {} if allow_download else {"local_files_only": True}
            self._model = TextEmbedding(model_name=model_name, cache_dir=cache_dir, **kwargs)
        except Exception as exc:  # not downloaded, not installed, or offline: all mean "unavailable"
            raise EmbedderUnavailable(f"{model_name}: {type(exc).__name__}: {str(exc)[:200]}") from exc

    def _embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [[float(x) for x in vec] for vec in self._model.embed([t[: MAX_CHARS + 200] for t in texts])]

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return self._embed(texts)

    def embed_query(self, query: str) -> list[float]:
        return self._embed([QUERY_PREFIX + query])[0]


def load_embedder(settings: Settings | None = None, *, allow_download: bool = False) -> Embedder | None:
    """The real embedder, or ``None`` (with a log line saying why) when the model is not present."""
    settings = settings or get_settings()
    try:
        return FastEmbedder(settings.embed_model, str(settings.fastembed_cache_path), allow_download=allow_download)
    except EmbedderUnavailable as exc:
        log.warning("embed.unavailable", reason=str(exc), hint="run `regthreads embed --download` once")
        return None


def embedding_text(title: str, summary: str | None, text: str | None, excerpt: str | None = None) -> str:
    """§6.5: ``title + "\\n" + summary``, or the first 1,500 characters of the text when there is no summary."""
    body = summary or (text or excerpt or "")
    return f"{title}\n{body[:MAX_CHARS]}"


# --------------------------------------------------------------------------- the query-side embedder (search)
_UNSET: Any = object()
_query_embedder: Any = _UNSET


def query_embedder() -> Embedder | None:
    """The embedder `/api/v1/search` and the UI search use, loaded once per process and never downloaded
    implicitly. ``None`` means "keyword search only"."""
    global _query_embedder
    if _query_embedder is _UNSET:
        _query_embedder = load_embedder()
    return _query_embedder  # type: ignore[no-any-return]


def set_query_embedder(embedder: Embedder | Any | None = _UNSET) -> None:
    """Install (tests) or reset (no argument) the process-wide query embedder."""
    global _query_embedder
    _query_embedder = embedder
