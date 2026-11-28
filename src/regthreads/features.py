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
    Feature(
        "news_layer",
        "Follow news coverage",
        "Collect news articles. Only a short excerpt and an own-words summary are kept, and they attach to stories.",
    ),
    Feature(
        "community_layer",
        "Follow community chatter",
        "Collect forum posts about regulation, shown apart as unverified. The author is never stored.",
    ),
    Feature(
        "company_layer",
        "Follow watchlist companies",
        "Collect company filings and newsroom posts, and link documents to the companies they name.",
    ),
    Feature(
        "digest", "Build the daily digest", "Write the morning summary of what changed and store it in the archive."
    ),
    Feature(
        "digest_email",
        "Send the digest by email",
        "Email the daily digest. Without mail settings it only reports that it is not set up.",
    ),
    Feature(
        "digest_telegram",
        "Send the digest on Telegram",
        "Post the daily digest to Telegram. Without bot settings it only reports that it is not set up.",
    ),
    Feature(
        "atom_feed",
        "Publish the Atom feed",
        "Offer the latest relevant documents as a feed that any feed reader can follow.",
    ),
    Feature(
        "guided_tour",
        "Show the first-visit tour",
        "Offer the short guided tour of the briefing page the first time someone opens it.",
    ),
    Feature(
        "health_checks",
        "Check that the sources are healthy",
        "Every hour, look for sources that stopped delivering, a tripped breaker, spent budget or failed parsing.",
    ),
    Feature(
        "alerts_email",
        "Email alerts",
        "Send new alerts by email. Without mail settings it only reports that it is not set up.",
    ),
    Feature(
        "alerts_telegram",
        "Telegram alerts",
        "Send new alerts to Telegram. Without bot settings it only reports that it is not set up.",
    ),
    Feature(
        "prune",
        "Clear old fetch history",
        "Delete fetch records older than 90 days, always keeping each source's latest one.",
    ),
    Feature(
        "backfill",
        "Allow a historical backfill",
        "Permit the archive and bulk-extraction commands. Off until someone decides to spend the time and money.",
        default=False,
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


#: Settings-page grouping, in the order a reader thinks of the work (owner's request).
GROUPS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("collecting", "Collecting", ("fetch", "news_layer", "community_layer", "company_layer", "backfill")),
    ("reading", "Reading documents", ("parse", "ocr")),
    ("understanding", "Understanding them", ("extract_rules", "relevance_gate", "llm_extraction", "embeddings")),
    (
        "connecting",
        "Connecting them",
        ("link_citations", "announcement_pairing", "similarity_links", "threading", "thread_summaries"),
    ),
    (
        "telling",
        "Telling you about it",
        ("digest", "digest_email", "digest_telegram", "alerts_email", "alerts_telegram", "atom_feed"),
    ),
    ("upkeep", "Keeping watch", ("health_checks", "prune")),
    ("interface", "The interface", ("guided_tour",)),
)


def grouped(session: Session) -> list[tuple[str, list[tuple[Feature, bool]]]]:
    """Every switch with its state, in the Settings page's groups. A switch missing from `GROUPS` would be
    invisible to the owner, so a unit test asserts every registry key is in exactly one group."""
    state = {f.key: on for f, on in listing(session)}
    return [(title, [(get(k), state[k]) for k in keys]) for _id, title, keys in GROUPS]
