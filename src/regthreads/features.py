"""Feature switches (owner's request, applies to every phase).

A registry of named capabilities, each with a key, a plain-English label, a one-line description and a
default. State lives in `pipeline_state['features']` (`db/repo/features.py`). Every optional capability
asks :func:`is_enabled` before it runs; a stage that is off logs the skip and returns cleanly.

Sources keep their own `enabled` flag in `config/sources.yaml` — these switches are for *stages and
capabilities*, not for individual sources.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from regthreads.db.repo import features as repo


@dataclass(frozen=True)
class Feature:
    key: str
    label: str
    description: str
    default: bool = True


#: Phase 1 introduced the four pipeline stages; Phase 2 adds ocr, llm_extraction and relevance_gate.
REGISTRY: tuple[Feature, ...] = (
    Feature("fetch", "Collect from sources", "Download new documents from the enabled RBI and SEBI sources."),
    Feature("parse", "Read documents", "Turn downloaded PDFs and pages into text and detect their language."),
    Feature(
        "extract_rules",
        "Read the key facts",
        "Pull reference numbers, dates, who it applies to and what changed, using fixed rules.",
    ),
    Feature(
        "link_citations",
        "Connect cited circulars",
        "Link a document to the earlier circulars it cites, and resolve citations that were waiting.",
    ),
    Feature(
        "ocr",
        "Read scanned pages",
        "Run text recognition on PDF pages that are scans. Needs Tesseract; without it scans keep native text only.",
    ),
    Feature(
        "llm_extraction",
        "Summarise with the language model",
        "Ask the language model to write summaries and fill what the rules missed. It costs money, within the caps.",
    ),
    Feature(
        "relevance_gate",
        "Filter out irrelevant documents",
        "Skip documents that are clearly not about payments or lending. Off, every document counts as relevant.",
    ),
    Feature(
        "embeddings",
        "Compute document fingerprints",
        "Turn each document into a numeric fingerprint for meaning-based search and for finding similar items.",
    ),
    Feature(
        "similarity_links",
        "Suggest related documents",
        "Link documents that read alike. These are suggestions only and never merge stories.",
    ),
    Feature(
        "announcement_pairing",
        "Pair press releases with circulars",
        "Connect an RBI or SEBI press release to the circular it announces, from the same issuer within three days.",
    ),
    Feature(
        "threading",
        "Group documents into stories",
        "Gather a circular and its amendments, extensions and follow-ups into one story with a current deadline.",
    ),
    Feature(
        "thread_summaries",
        "Summarise stories with the language model",
        "Write a short summary of each story when it changes, at most once a day each. Costs money, within the caps.",
    ),
)
_BY_KEY = {f.key: f for f in REGISTRY}


class UnknownFeature(KeyError):
    """The key is not in :data:`REGISTRY`."""


def get(key: str) -> Feature:
    try:
        return _BY_KEY[key]
    except KeyError:
        raise UnknownFeature(f"unknown feature {key!r}; known: {', '.join(_BY_KEY)}") from None


def is_enabled(session: Session, key: str) -> bool:
    feature = get(key)
    return repo.overrides(session).get(key, feature.default)


def listing(session: Session) -> list[tuple[Feature, bool]]:
    state = repo.overrides(session)
    return [(f, state.get(f.key, f.default)) for f in REGISTRY]


def set_enabled(session: Session, key: str, enabled: bool) -> Feature:
    feature = get(key)
    repo.set_override(session, key, enabled)
    return feature
