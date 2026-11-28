"""Pydantic models for every structured LLM output (§5.6, §5.7, §5.8) - the single source of truth.

The JSON schema sent to a provider is *generated* from these models and passed through
`client.simplify_schema` for the target model's nullable style. Pydantic validates whatever comes back,
native enforcement or not.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from regthreads.extract.llm.client import nullable_style_for, simplify_schema

DocKindName = Literal[
    "circular", "master_direction", "master_circular", "notification", "press_release", "draft",
    "faq", "order", "exchange_filing", "company_pr", "article", "post",
]  # fmt: skip


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EffectiveDateEntry(_Strict):
    date: str
    scope: str
    is_deadline: bool


class ExtractionResult(_Strict):
    doc_kind: DocKindName
    summary: str = Field(description="2-3 sentences, plain English, what changed and for whom. Own words.")
    key_changes: list[str] = Field(description="Up to 5 concrete bullets: limits, dates, obligations, removals.")
    change_type: Literal["new", "amendment", "extension", "withdrawal", "clarification"]
    change_type_confidence: float
    effective_date: str | None = Field(description="YYYY-MM-DD or null")
    effective_date_kind: Literal["explicit", "immediate", "relative", "phased", "unknown", "not_applicable"]
    effective_date_confidence: float
    effective_dates: list[EffectiveDateEntry]
    applies_to: list[str] = Field(description="Codes from the vocabulary only.")
    applies_to_exclusions: list[str]
    applies_to_confidence: float
    references_out: list[str] = Field(
        description="Cited circular/notification reference numbers exactly as written."
    )
    verticals: list[Literal["payments", "lending", "other"]]
    relevance_score: float
    mentions_issuers: list[Literal["RBI", "SEBI", "NPCI", "BSE"]] = Field(
        description="Regulators and exchanges the document is issued by or explicitly refers to."
    )
    mentions_companies: list[str]
    needs_review: bool
    review_reason: str | None

    @field_validator(
        "change_type_confidence", "effective_date_confidence", "applies_to_confidence", "relevance_score"
    )
    @classmethod
    def _unit_interval(cls, v: float) -> float:
        """Providers return 85 for 0.85 now and then; clamping is kinder than discarding the call."""
        return _clamp(v)

    @field_validator("key_changes")
    @classmethod
    def _at_most_five(cls, v: list[str]) -> list[str]:
        return v[:5]


class LightResult(_Strict):
    """§5.8 - editorial/community items. Nothing else from the article is ever persisted."""

    summary: str
    references_out: list[str]
    mentions_issuers: list[str]
    mentions_companies: list[str]
    topics: list[Literal["payments", "lending", "other"]]
    relevance_score: float
    sentiment: Literal["negative", "neutral", "positive"]
    is_rumour: bool

    @field_validator("relevance_score")
    @classmethod
    def _unit_interval(cls, v: float) -> float:
        return _clamp(v)


class ThreadSummaryResult(_Strict):
    """§5.7."""

    title: str
    summary: str
    current_state: str
    open_questions: list[str]


def schema_for(model_class: type[BaseModel], model: str) -> dict[str, Any]:
    """The provider-ready JSON schema of one output model."""
    return simplify_schema(model_class.model_json_schema(), nullable_style=nullable_style_for(model))


def extraction_schema(model: str) -> dict[str, Any]:
    return schema_for(ExtractionResult, model)
