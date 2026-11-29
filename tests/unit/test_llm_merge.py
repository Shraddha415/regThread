"""§5.6: schemas, prompts, the input window and the field-level merge policy. Pure; no model, no database."""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest
from pydantic import ValidationError

from regthreads.extract.llm import merge, prompts
from regthreads.extract.llm.runner import text_window
from regthreads.extract.llm.schemas import (
    ExtractionResult,
    LightResult,
    ThreadSummaryResult,
    extraction_schema,
    schema_for,
)
from tests.llm_helpers import INVALID_PAYLOAD, OK_PAYLOAD, payload

PUBLISHED = dt.date(2026, 9, 22)
VOCAB = {"PA", "PPI_ISSUER", "SCB", "NBFC", "RRB"}


def rules(**kw: Any) -> merge.RulesState:
    base: dict[str, Any] = {
        "doc_kind": "circular", "references_out": ["RBI/2025-26/1"], "effective_date": None,
        "effective_date_kind": "unknown", "effective_date_confidence": 0.2, "effective_dates": [],
        "applies_to": [], "applies_to_exclusions": [], "applies_to_confidence": 0.1,
        "change_type": "new", "change_type_confidence": 0.3, "verticals": ["other"], "relevance_score": 0.0,
        "scores": {"payments": 0.0, "lending": 0.0}, "review_reason": None, "own_references": {"RBI/2026-27/9"},
    }  # fmt: skip
    return merge.RulesState(**{**base, **kw})


def run(llm: dict[str, Any] | None = None, **kw: Any) -> merge.Merged:
    return merge.merge(
        rules(**kw), ExtractionResult.model_validate(llm or OK_PAYLOAD), published=PUBLISHED,
        vocabulary=VOCAB, model="test/model", version=1,
    )  # fmt: skip


# --------------------------------------------------------------------------- schema and prompt
def test_the_ok_fixture_validates_and_the_invalid_one_does_not() -> None:
    assert ExtractionResult.model_validate(OK_PAYLOAD).doc_kind == "circular"
    with pytest.raises(ValidationError):
        ExtractionResult.model_validate(INVALID_PAYLOAD)


def test_the_schema_is_generated_from_the_model_and_matches_the_contract() -> None:
    schema = extraction_schema("test/model")
    assert schema["additionalProperties"] is False and "$defs" not in schema
    assert set(schema["required"]) == set(ExtractionResult.model_fields)
    assert len(schema["required"]) == 19  # §5.6's 18 fields + mentions_issuers (F057, D-138)
    assert schema["properties"]["doc_kind"]["enum"][0] == "circular"
    assert schema["properties"]["effective_dates"]["items"]["required"] == ["date", "scope", "is_deadline"]
    text = str(schema)
    for dropped in ("maxLength", "default", "title", "minimum"):
        assert dropped not in text


def test_nullable_fields_follow_the_models_provider_style() -> None:
    union = extraction_schema("anthropic/claude-x")["properties"]["effective_date"]
    flag = extraction_schema("gemini/gemini-2.5-flash")["properties"]["effective_date"]
    assert union["type"] == ["string", "null"]
    assert flag["type"] == "string" and flag["nullable"] is True


def test_the_light_and_thread_summary_schemas_exist() -> None:
    assert "is_rumour" in schema_for(LightResult, "x/y")["required"]
    assert set(schema_for(ThreadSummaryResult, "x/y")["required"]) == {"title", "summary", "current_state", "open_questions"}


def test_confidences_are_clamped_not_rejected() -> None:
    result = ExtractionResult.model_validate(payload(relevance_score=85, change_type_confidence=-1, key_changes=list("abcdefg")))
    assert (result.relevance_score, result.change_type_confidence, len(result.key_changes)) == (1.0, 0.0, 5)


def test_the_system_prompt_is_verbatim_with_the_vocabulary_filled_in() -> None:
    text = prompts.extract_system([("PA", "Payment Aggregators"), ("RE_ALL", "All regulated entities")])
    assert text.startswith("You are the extraction component of RegThreads")
    assert "10. Confidences are 0-1 floats reflecting how explicit the text is." in text
    assert "11. mentions_issuers:" in text  # the one rule added after §5.6 (F057)
    assert "PA — Payment Aggregators\nRE_ALL — All regulated entities" in text
    assert "{vocabulary}" not in text
    assert "Never invent a date." in text and "Exclude the document's own number." in text
    assert prompts.load("extract_light") and prompts.load("thread_summary")


# --------------------------------------------------------------------------- input window
def test_a_short_text_is_not_windowed_and_a_long_one_keeps_head_and_tail() -> None:
    assert text_window("abc", 24000) == "abc"
    long = "H" * 30000 + "T" * 5000
    windowed = text_window(long, 24000)
    assert windowed.startswith("H" * 20000) and windowed.endswith("T" * 4000) and "\n[…]\n" in windowed
    assert len(windowed) == 20000 + len("\n[…]\n") + 4000


# --------------------------------------------------------------------------- references
def test_llm_references_pass_through_the_grammars_and_the_rest_are_reported() -> None:
    merged = run()
    assert merged.values["references_out"] == ["RBI/2025-26/1", "RBI/2025-26/148"]  # union, rules first
    assert merged.meta["llm"]["unrecognized_refs"] == ["not a reference at all"]
    assert "reference_number" not in merged.values and "reference_aliases" not in merged.values  # identity: rules only


def test_the_documents_own_number_is_not_a_citation() -> None:
    merged = run(payload(references_out=["RBI/2026-27/9", "RBI/2024-25/3"]))
    assert merged.values["references_out"] == ["RBI/2025-26/1", "RBI/2024-25/3"]


# --------------------------------------------------------------------------- effective date
def test_rules_win_the_date_when_confident() -> None:
    merged = run(effective_date=dt.date(2026, 10, 1), effective_date_kind="explicit", effective_date_confidence=0.90)
    assert "effective_date" not in merged.values
    assert merged.meta["effective_date"]["source"] == "rules"
    assert merged.meta["effective_date"]["alt"] == [{"date": "2027-04-01", "kind": "explicit"}]


def test_the_llm_wins_when_rules_are_unsure_and_it_is_more_confident() -> None:
    merged = run()
    assert merged.values["effective_date"] == dt.date(2027, 4, 1) and merged.values["effective_date_kind"] == "explicit"
    assert merged.values["effective_dates"] == [{"date": "2027-04-01", "scope": "all payment aggregators", "is_deadline": False}]
    assert merged.meta["effective_date"] == {"source": "llm", "confidence": 0.95, "alt": [{"date": "None", "kind": "unknown"}]}


def test_rules_keep_the_date_when_the_llm_is_not_more_confident() -> None:
    merged = run(payload(effective_date_confidence=0.5), effective_date_confidence=0.6, effective_date_kind="explicit")
    assert "effective_date" not in merged.values and merged.meta["effective_date"]["source"] == "rules"


@pytest.mark.parametrize("bad", ["2019-01-01", "2040-01-01", "next April", "2026-13-40"])
def test_an_llm_date_outside_the_5_2_window_or_unparseable_is_discarded(bad: str) -> None:
    merged = run(payload(effective_date=bad, effective_date_kind="explicit"))
    assert "effective_date" not in merged.values and merged.meta["effective_date"]["source"] == "rules"


def test_an_llm_not_applicable_needs_no_date() -> None:
    merged = run(payload(effective_date=None, effective_date_kind="not_applicable", effective_dates=[]))
    assert merged.values["effective_date_kind"] == "not_applicable" and merged.values["effective_date"] is None


# --------------------------------------------------------------------------- applies_to
def test_applies_to_comes_from_the_llm_when_rules_are_unsure_and_only_in_the_vocabulary() -> None:
    merged = run(payload(applies_to=["PA", "MADE_UP"], applies_to_exclusions=["RRB", "ALSO_FAKE"]))
    assert merged.values["applies_to"] == ["PA"] and merged.values["applies_to_exclusions"] == ["RRB"]
    assert merged.meta["llm"]["unknown_applies_to"] == ["ALSO_FAKE", "MADE_UP"]
    assert merged.meta["applies_to"]["source"] == "llm"


def test_trusted_rules_keep_applies_to_and_an_all_invalid_llm_answer_changes_nothing() -> None:
    assert "applies_to" not in run(applies_to=["SCB"], applies_to_confidence=0.9).values
    assert "applies_to" not in run(payload(applies_to=["NOPE"])).values


# --------------------------------------------------------------------------- change type
@pytest.mark.parametrize(
    ("rules_type", "rules_conf", "llm_type", "llm_conf", "winner"),
    [
        ("amendment", 0.80, "extension", 0.85, "rules"),  # title cue beats the LLM below 0.90
        ("amendment", 0.80, "extension", 0.90, "llm"),
        ("amendment", 0.60, "extension", 0.65, "rules"),  # body cue loses only to >= 0.70
        ("amendment", 0.60, "extension", 0.70, "llm"),
        ("new", 0.30, "clarification", 0.49, "rules"),  # the default loses to >= 0.50 (F049)
        ("new", 0.30, "clarification", 0.50, "llm"),
    ],
)
def test_change_type_policy(rules_type: str, rules_conf: float, llm_type: str, llm_conf: float, winner: str) -> None:
    merged = run(payload(change_type=llm_type, change_type_confidence=llm_conf), change_type=rules_type, change_type_confidence=rules_conf)
    assert merged.meta["change_type"]["source"] == winner
    assert merged.values.get("change_type", rules_type) == (llm_type if winner == "llm" else rules_type)


# --------------------------------------------------------------------------- verticals
def test_the_llm_decides_only_the_verticals_whose_score_is_in_the_band() -> None:
    """F058: payments 0.4 is undecided, lending 0.9 is not - the LLM cannot take lending away."""
    merged = run(
        payload(verticals=["payments"], relevance_score=0.77),
        verticals=["payments", "lending"], relevance_score=0.9, scores={"payments": 0.4, "lending": 0.9},
    )  # fmt: skip
    assert merged.values["verticals"] == ["payments", "lending"]
    assert merged.values["relevance_score"] == 0.77  # the band decided, so the LLM's relevance applies
    merged = run(
        payload(verticals=["other"], relevance_score=0.1),
        verticals=["payments", "lending"], relevance_score=0.9, scores={"payments": 0.4, "lending": 0.9},
    )  # fmt: skip
    assert merged.values["verticals"] == ["lending"]


def test_outside_the_band_rules_decide_everything() -> None:
    merged = run(payload(verticals=["payments"], relevance_score=0.99), verticals=["other"], scores={"payments": 0.1, "lending": 0.0})
    assert merged.values["verticals"] == ["other"] and "relevance_score" not in merged.values
    assert merged.meta["verticals"]["source"] == "rules"


# --------------------------------------------------------------------------- LLM-owned fields and review flags
def test_summary_key_changes_and_companies_come_from_the_llm_and_doc_kind_only_when_rules_have_none() -> None:
    merged = run(doc_kind=None)
    assert merged.values["summary"].startswith("Payment aggregators must") and len(merged.values["key_changes"]) == 2
    assert merged.values["doc_kind"] == "circular" and merged.meta["llm"]["mentions_companies"] == ["Acme Pay"]
    assert "doc_kind" not in run(doc_kind="master_direction").values


def test_review_reasons_the_llm_resolved_are_cleared_and_its_own_flag_is_added() -> None:
    merged = run(review_reason="effective_date_unknown;no_addressee_block;modifier_without_target", change_type="amendment")
    assert merged.values["needs_review"] is False and merged.values["review_reason"] is None
    flagged = run(payload(needs_review=True, review_reason="date ambiguous"), review_reason="effective_date_unknown")
    assert flagged.values["needs_review"] is True and flagged.values["review_reason"] == "llm:date ambiguous"


def test_a_modifier_that_still_cites_nothing_stays_flagged() -> None:
    merged = run(payload(references_out=[], change_type="amendment", change_type_confidence=0.95), references_out=[],
                 review_reason="modifier_without_target", change_type="new")  # fmt: skip
    assert merged.values["review_reason"] == "modifier_without_target"


def test_every_decision_is_recorded_as_source_confidence_alt() -> None:
    meta = run().meta
    for name in ("references_out", "effective_date", "applies_to", "change_type", "verticals", "summary", "needs_review"):
        extra = {"scores"} if name == "verticals" else set()  # the rules' own scores ride along (review §5.6)
        assert set(meta[name]) == {"source", "confidence", "alt"} | extra, name
    assert meta["llm"]["model"] == "test/model" and meta["llm"]["version"] == 1
