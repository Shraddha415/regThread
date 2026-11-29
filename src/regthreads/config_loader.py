"""Load and validate `config/*.yaml` into Pydantic models (§4.4-§4.8, §9).

Every registry file is parsed with `extra="forbid"`, so a misspelled key is an error at startup rather
than a setting that silently does nothing. On top of per-file validation, :class:`ConfigBundle` runs the
cross-file checks that no single file can make on its own:

* every `parent_code` in `entity_types.yaml` resolves, and the parent graph is acyclic — §4.7 turns
  `parent_code` into a *semantic implication* used by the API filter and the §11.2 accuracy metric, so
  a dangling or cyclic parent is a wrong answer or a hang, not a cosmetic error;
* every entity-type code referenced from `watchlist.yaml` (`regulated_as`), from a source's
  `default_applies_to`, and from `keywords.yaml` (`applies_to_hints`) exists in the vocabulary;
* source keys and company keys are unique;
* a company with `enabled: true` and no `bse_scrip_code` is fine (private companies have none), but a
  `bse_scrip_code` that is not digits is refused — that is how the Appendix A V9 placeholder `"VERIFY"`
  would otherwise reach api.bseindia.com as a query parameter.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy.orm import Session

from regthreads.db.models import LinkType
from regthreads.db.repo import companies as companies_repo
from regthreads.db.repo import entity_types as entity_types_repo
from regthreads.db.repo import sources as sources_repo
from regthreads.db.repo._common import SyncResult

DEFAULT_CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"


class ConfigError(ValueError):
    """A registry file is malformed, or two files disagree."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------- sources.yaml (§4.4)
class SourceConfig(_Strict):
    key: str
    name: str
    source_type: Literal["regulator", "exchange", "company", "editorial", "community"]
    issuer: str
    fetch_kind: Literal["rss", "html_list", "json_api"]
    url: str
    cadence_minutes: int = Field(gt=0)
    expected_max_gap_hours: int = Field(gt=0)
    retention: Literal["full", "excerpt", "metadata"] = "full"
    is_fact_source: bool = True
    enabled: bool = True
    config: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _non_fact_sources_never_keep_bodies(self) -> SourceConfig:
        """§13.4-5 / §4.3: editorial and community bodies are never persisted."""
        if self.source_type in {"editorial", "community"}:
            if self.is_fact_source:
                raise ValueError(f"{self.key}: {self.source_type} sources must set is_fact_source: false")
            if self.retention == "full":
                raise ValueError(f"{self.key}: {self.source_type} sources must not use retention: full")
        return self

    @property
    def default_applies_to(self) -> list[str]:
        codes = self.config.get("default_applies_to", [])
        return list(codes) if isinstance(codes, list) else []


class SourcesFile(_Strict):
    sources: list[SourceConfig]


# --------------------------------------------------------------------------- watchlist.yaml (§4.5)
class CompanyConfig(_Strict):
    key: str
    name: str
    aliases: list[str] = Field(default_factory=list)
    bse_scrip_code: str | None = None
    nse_symbol: str | None = None
    isin: str | None = None
    newsroom_feed_url: str | None = None
    vertical: Literal["payments", "lending", "other"] = "payments"
    regulated_as: list[str] = Field(default_factory=list)
    enabled: bool = True

    @field_validator("bse_scrip_code")
    @classmethod
    def _scrip_code_is_digits(cls, v: str | None) -> str | None:
        """Appendix A V9: refuse the literal `VERIFY` placeholder, and anything else non-numeric."""
        if v is not None and not v.isdigit():
            raise ValueError(f"bse_scrip_code must be digits, got {v!r} — verify it on bseindia.com first")
        return v


class WatchlistFile(_Strict):
    companies: list[CompanyConfig]


# --------------------------------------------------------------------------- entity_types.yaml (§4.6)
class EntityTypeConfig(_Strict):
    code: str
    label: str
    regulator: Literal["RBI", "SEBI", "NPCI"]
    aliases: list[str] = Field(default_factory=list)
    parent_code: str | None = None

    @field_validator("aliases")
    @classmethod
    def _aliases_are_lowercase(cls, v: list[str]) -> list[str]:
        """§4.6: aliases are lowercase match strings; a capital would never match."""
        bad = [a for a in v if a != a.lower()]
        if bad:
            raise ValueError(f"aliases must be lowercase: {bad}")
        return v


class EntityTypesFile(_Strict):
    entity_types: list[EntityTypeConfig]


# --------------------------------------------------------------------------- keywords.yaml (§4.8)
class VerticalKeywords(_Strict):
    high: list[str]
    medium: list[str]
    weights: dict[str, float]


class NegativeKeywords(_Strict):
    terms: list[str]
    weight: float


class AppliesToHintGroup(_Strict):
    codes: list[str]
    scores: dict[str, float]


class AppliesToHints(_Strict):
    ad_bank_only: dict[str, float]
    any_of: list[AppliesToHintGroup]


class Gate(_Strict):
    terms: list[str]


class KeywordsFile(_Strict):
    payments: VerticalKeywords
    lending: VerticalKeywords
    negative: NegativeKeywords
    department_hints: dict[str, dict[str, float]]
    applies_to_hints: AppliesToHints
    sebi_gate: Gate
    editorial_gate: Gate


# --------------------------------------------------------------------------- linking.yaml (§6.1)
class CitationThresholds(_Strict):
    exact_confidence: float = Field(default=0.95, ge=0, le=1)
    trigram_confidence: float = Field(default=0.85, ge=0, le=1)
    trigram_min_similarity: float = Field(default=0.90, ge=0, le=1)
    cited_date_tolerance_days: int = Field(default=3, ge=0)


def _unit(v: float) -> float:
    if not 0.0 <= v <= 1.0:
        raise ValueError(f"must be between 0 and 1, got {v}")
    return v


class EdgeThresholds(_Strict):
    supersedes_confidence: float = 0.90
    implements_confidence: float = 0.80
    reports_on_confidence: float = 0.65
    #: §6.1 `company_response`: a filing that cites the reference; or, by embedding, a nearby similar document
    #: for a company regulated as one of its addressees.
    company_response_confidence: float = 0.75
    company_response_embedding_confidence: float = 0.55
    company_response_cosine_min: float = 0.75
    company_response_window_days: int = Field(default=45, ge=0)
    #: §6.1 `implements` from an LLM mention: NPCI text mentions RBI, an RBI document in the 60 days before.
    implements_embedding_confidence: float = 0.60
    implements_cosine_min: float = 0.75
    implements_window_days: int = Field(default=60, ge=0)

    @model_validator(mode="after")
    def _ranges(self) -> EdgeThresholds:
        for name in type(self).model_fields:
            if name.endswith(("confidence", "cosine_min")):
                _unit(getattr(self, name))
        return self


class PairingThresholds(_Strict):
    window_days: int = Field(default=3, ge=0)
    min_title_jaccard: float = 0.5
    announces_confidence: float = 0.85

    _v = field_validator("min_title_jaccard", "announces_confidence")(_unit)


class SimilarityThresholds(_Strict):
    neighbours: int = Field(default=20, gt=0)
    window_days: int = Field(default=30, ge=0)
    similar_cosine_min: float = 0.80
    similar_cosine_max: float = 0.95
    similar_confidence_min: float = 0.40
    similar_confidence_max: float = 0.60
    reports_on_cosine_min: float = 0.78
    reports_on_confidence: float = 0.45
    discusses_cosine_min: float = 0.80
    discusses_confidence: float = 0.35

    @model_validator(mode="after")
    def _ranges(self) -> SimilarityThresholds:
        for name in type(self).model_fields:
            if name not in ("neighbours", "window_days"):
                _unit(getattr(self, name))
        if self.similar_cosine_max <= self.similar_cosine_min:
            raise ValueError("similar_cosine_max must exceed similar_cosine_min")
        if self.similar_confidence_max < self.similar_confidence_min:
            raise ValueError("similar_confidence_max must not be below similar_confidence_min")
        return self


class ThreadThresholds(_Strict):
    strong_min_confidence: float = 0.8
    max_members: int = Field(default=60, gt=1)
    settled_after_days: int = Field(default=90, gt=0)
    second_thread_min_confidence: float = 0.6
    leaf_attach_min_confidence: dict[str, float] = Field(
        default_factory=lambda: {"default": 0.45, "discusses": 0.35, "reports_on": 0.45, "company_response": 0.55}
    )
    summary_max_per_day: int = Field(default=1, gt=0)

    @model_validator(mode="after")
    def _ranges(self) -> ThreadThresholds:
        _unit(self.strong_min_confidence)
        _unit(self.second_thread_min_confidence)
        if "default" not in self.leaf_attach_min_confidence:
            raise ValueError("leaf_attach_min_confidence needs a `default`")
        known = {m.value for m in LinkType}
        for key, value in self.leaf_attach_min_confidence.items():
            if key != "default" and key not in known:
                raise ValueError(f"leaf_attach_min_confidence: {key!r} is not a link_type")
            _unit(value)
        return self

    def leaf_threshold(self, link_type: str) -> float:
        return self.leaf_attach_min_confidence.get(link_type, self.leaf_attach_min_confidence["default"])


class LinkingFile(_Strict):
    citations: CitationThresholds = Field(default_factory=CitationThresholds)
    edges: EdgeThresholds = Field(default_factory=EdgeThresholds)
    pairing: PairingThresholds = Field(default_factory=PairingThresholds)
    similarity: SimilarityThresholds = Field(default_factory=SimilarityThresholds)
    threads: ThreadThresholds = Field(default_factory=ThreadThresholds)


def load_linking(config_dir: Path | None = None) -> LinkingFile:
    """`config/linking.yaml`, or the §6.1 defaults when the file is absent (a fresh checkout still works)."""
    path = (config_dir or DEFAULT_CONFIG_DIR) / "linking.yaml"
    if not path.is_file():
        return LinkingFile()
    try:
        return LinkingFile(**(_read(path) or {}))
    except Exception as exc:
        raise ConfigError(f"invalid configuration in {path}: {exc}") from exc


class HolidaysFile(_Strict):
    """`config/holidays.yaml` (§8.2): ``holidays: {<year>: [YYYY-MM-DD, ...]}``. An empty list is legal."""

    holidays: dict[int, list[dt.date]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _dates_belong_to_their_year(self) -> HolidaysFile:
        for year, days in self.holidays.items():
            wrong = [d.isoformat() for d in days if d.year != year]
            if wrong:
                raise ValueError(f"holidays under {year} fall in another year: {', '.join(wrong)}")
        return self

    @property
    def dates(self) -> frozenset[dt.date]:
        return frozenset(d for days in self.holidays.values() for d in days)


def load_holidays(config_dir: Path | None = None) -> HolidaysFile:
    """`config/holidays.yaml`; a missing file means no holidays (staleness is still correct)."""
    path = (config_dir or DEFAULT_CONFIG_DIR) / "holidays.yaml"
    if not path.is_file():
        return HolidaysFile()
    try:
        return HolidaysFile(**(_read(path) or {}))
    except Exception as exc:
        raise ConfigError(f"invalid configuration in {path}: {exc}") from exc


# --------------------------------------------------------------------------- bundle
class ConfigBundle(_Strict):
    sources: list[SourceConfig]
    companies: list[CompanyConfig]
    entity_types: list[EntityTypeConfig]
    keywords: KeywordsFile

    @property
    def entity_codes(self) -> set[str]:
        return {e.code for e in self.entity_types}

    @model_validator(mode="after")
    def _cross_check(self) -> ConfigBundle:
        self._check_unique_keys()
        self._check_entity_graph()
        self._check_code_references()
        return self

    def _check_unique_keys(self) -> None:
        for label, keys in (
            ("source", [s.key for s in self.sources]),
            ("company", [c.key for c in self.companies]),
            ("entity type", [e.code for e in self.entity_types]),
        ):
            dupes = sorted({k for k in keys if keys.count(k) > 1})
            if dupes:
                raise ValueError(f"duplicate {label} keys: {dupes}")

    def _check_entity_graph(self) -> None:
        """Every parent resolves, and no cycles (§4.7 walks this graph at query time)."""
        parents = {e.code: e.parent_code for e in self.entity_types}
        dangling = sorted({p for p in parents.values() if p is not None and p not in parents})
        if dangling:
            raise ValueError(f"entity_types parent_code does not resolve: {dangling}")
        for code in parents:
            seen: set[str] = set()
            cursor: str | None = code
            while cursor is not None:
                if cursor in seen:
                    raise ValueError(f"entity_types parent_code cycle through {code!r}")
                seen.add(cursor)
                cursor = parents[cursor]

    def _check_code_references(self) -> None:
        known = self.entity_codes
        problems: list[str] = []
        for company in self.companies:
            unknown = sorted(set(company.regulated_as) - known)
            if unknown:
                problems.append(f"watchlist {company.key}.regulated_as: {unknown}")
        for source in self.sources:
            unknown = sorted(set(source.default_applies_to) - known)
            if unknown:
                problems.append(f"sources {source.key}.config.default_applies_to: {unknown}")
        for i, group in enumerate(self.keywords.applies_to_hints.any_of):
            unknown = sorted(set(group.codes) - known)
            if unknown:
                problems.append(f"keywords applies_to_hints.any_of[{i}].codes: {unknown}")
        if problems:
            raise ValueError("unknown entity_type codes — " + "; ".join(problems))


def _read(path: Path) -> Any:
    if not path.is_file():
        raise ConfigError(f"missing config file: {path}")
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path.name} is not valid YAML: {exc}") from exc


def load_config(config_dir: Path | None = None) -> ConfigBundle:
    """Parse and validate every registry file. Raises :class:`ConfigError` with the file named."""
    directory = config_dir or DEFAULT_CONFIG_DIR
    try:
        return ConfigBundle(
            sources=SourcesFile(**_read(directory / "sources.yaml")).sources,
            companies=WatchlistFile(**_read(directory / "watchlist.yaml")).companies,
            entity_types=EntityTypesFile(**_read(directory / "entity_types.yaml")).entity_types,
            keywords=KeywordsFile(**_read(directory / "keywords.yaml")),
        )
    except ConfigError:
        raise
    except Exception as exc:
        raise ConfigError(f"invalid configuration in {directory}: {exc}") from exc


@dataclass(frozen=True)
class SyncReport:
    """What one `regthreads sources sync` did, per table."""

    sources: SyncResult
    companies: SyncResult
    entity_types: SyncResult

    def __str__(self) -> str:
        return (
            f"sources {self.sources.inserted}+/{self.sources.updated}~  "
            f"companies {self.companies.inserted}+/{self.companies.updated}~  "
            f"entity_types {self.entity_types.inserted}+/{self.entity_types.updated}~"
        )


def sync_to_db(session: Session, bundle: ConfigBundle | None = None) -> SyncReport:
    """Upsert the registries into the database (§9, §12 Phase 0).

    Entity types go first: `watchlist.regulated_as` and a source's `default_applies_to` reference their
    codes, and although neither is a database-level foreign key, ordering them this way means a partial
    failure never leaves rows pointing at a vocabulary that is not there yet.

    Idempotent (§13.4-8): a second run updates the same rows and inserts nothing.
    """
    data = bundle or load_config()
    return SyncReport(
        entity_types=entity_types_repo.upsert_many(session, data.entity_types),
        companies=companies_repo.upsert_many(session, data.companies),
        sources=sources_repo.upsert_many(session, data.sources),
    )
