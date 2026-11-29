"""A small deterministic embedder for tests. It never imports fastembed and never touches the network."""

from __future__ import annotations

import hashlib
import math
from collections.abc import Sequence

from regthreads.embed.model import DIMENSION, QUERY_PREFIX


def axis(i: int) -> list[float]:
    v = [0.0] * DIMENSION
    v[i] = 1.0
    return v


def at_cosine(base_axis: int, other_axis: int, cosine: float) -> list[float]:
    """A unit vector whose cosine with ``axis(base_axis)`` is ``cosine``."""
    v = [0.0] * DIMENSION
    v[base_axis] = cosine
    v[other_axis] = math.sqrt(max(0.0, 1 - cosine * cosine))
    return v


def hashed(text: str) -> list[float]:
    """A stable pseudo-random unit vector from the text (cosine between different texts is ~0)."""
    raw = hashlib.sha256(text.encode()).digest()
    v = [(raw[i % len(raw)] - 127.5) / 127.5 for i in range(DIMENSION)]
    norm = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / norm for x in v]


class FakeEmbedder:
    """``mapping``: substring -> vector. A text containing a key gets that vector, anything else a hash vector."""

    name = "fake/embedder"
    dim = DIMENSION

    def __init__(self, mapping: dict[str, list[float]] | None = None) -> None:
        self.mapping = mapping or {}
        self.documents: list[str] = []
        self.queries: list[str] = []

    def _vec(self, text: str) -> list[float]:
        for key, vec in self.mapping.items():
            if key in text:
                return vec
        return hashed(text)

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        self.documents.extend(texts)
        return [self._vec(t) for t in texts]

    def embed_query(self, query: str) -> list[float]:
        self.queries.append(query)
        return self._vec(query)


assert QUERY_PREFIX  # the real embedder prepends it; the fake sees the raw query on purpose
