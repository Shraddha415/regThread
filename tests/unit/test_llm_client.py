"""The LiteLLM seam (§5.6), offline. `litellm.completion` is monkeypatched; nothing leaves the machine."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import BaseModel, Field

from regthreads.extract.llm import client as client_module
from regthreads.extract.llm.caps import ModelCaps, probe_model, reset_cache, structured_mode
from regthreads.extract.llm.client import (
    LlmError,
    SchemaInvalid,
    call_llm,
    nullable_style_for,
    simplify_schema,
    strip_code_fences,
)
from regthreads.extract.llm.probe import ProbeExtraction, probe_schema, run_probe


@pytest.fixture(autouse=True)
def clear_caps_cache() -> None:
    reset_cache()


# =========================================================================== code fences
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('{"a": 1}', '{"a": 1}'),
        ('```json\n{"a": 1}\n```', '{"a": 1}'),
        ('```\n{"a": 1}\n```', '{"a": 1}'),
        ('  ```json\n{"a": 1}\n```  ', '{"a": 1}'),
        ('  {"a": 1}  ', '{"a": 1}'),
    ],
)
def test_code_fences_are_stripped(raw: str, expected: str) -> None:
    assert strip_code_fences(raw) == expected


def test_a_fence_inside_a_string_value_is_not_mangled() -> None:
    payload = '{"summary": "use ``` for code"}'
    assert strip_code_fences(payload) == payload


# =========================================================================== schema simplification
class Nested(BaseModel):
    date: str
    is_deadline: bool


class Sample(BaseModel):
    name: str = Field(description="kept", max_length=50)
    count: int = 3
    optional: str | None = None
    items: list[Nested] = Field(default_factory=list)


def test_defs_are_inlined() -> None:
    simplified = simplify_schema(Sample.model_json_schema(), nullable_style="union")
    assert "$defs" not in simplified
    item_schema = simplified["properties"]["items"]["items"]
    assert set(item_schema["properties"]) == {"date", "is_deadline"}


def test_rejected_keywords_are_dropped() -> None:
    """§5.6: providers reject or mishandle maxLength, default, title and friends."""
    simplified = simplify_schema(Sample.model_json_schema(), nullable_style="union")
    blob = str(simplified)
    for keyword in ("maxLength", "default", "title", "$defs"):
        assert keyword not in blob, f"{keyword} survived simplification"


def test_descriptions_survive() -> None:
    """The description is how the model learns what a field means; dropping it would be expensive."""
    simplified = simplify_schema(Sample.model_json_schema(), nullable_style="union")
    assert simplified["properties"]["name"]["description"] == "kept"


def test_nullable_union_style_for_anthropic_family() -> None:
    simplified = simplify_schema(Sample.model_json_schema(), nullable_style="union")
    assert simplified["properties"]["optional"]["type"] == ["string", "null"]
    assert "nullable" not in simplified["properties"]["optional"]


def test_nullable_flag_style_for_gemini() -> None:
    simplified = simplify_schema(Sample.model_json_schema(), nullable_style="flag")
    optional = simplified["properties"]["optional"]
    assert optional["type"] == "string"
    assert optional["nullable"] is True


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("vertex_ai/gemini-2.5-flash", "flag"),
        ("gemini/gemini-2.5-flash", "flag"),
        ("vertex_ai/claude-3-5-haiku", "union"),
        ("anthropic/claude-3-5-haiku", "union"),
        ("some/unknown-model", "union"),
    ],
)
def test_nullable_style_follows_the_model_family(model: str, expected: str) -> None:
    assert nullable_style_for(model) == expected


class Alt(BaseModel):
    b: int


class WithUnion(BaseModel):
    who: Nested | Alt


class WithDict(BaseModel):
    mapping: dict[str, Nested]


def test_a_genuine_union_is_refused_rather_than_silently_erased() -> None:
    """§5.6's keyword set cannot express a multi-branch union.

    The first version rebuilt the node with an `anyOf` key that the keyword filter then dropped, so the
    field became `{}` -- unconstrained, yet still listed in `required`. Refusing at schema-build time is
    the cheap failure; an unconstrained extraction field is the expensive one.
    """
    with pytest.raises(ValueError, match="unsupported union"):
        simplify_schema(WithUnion.model_json_schema(), nullable_style="union")


def test_no_field_is_ever_simplified_to_an_empty_schema() -> None:
    """The property that the union bug violated, asserted directly over the real probe schema."""
    schema = probe_schema("vertex_ai/claude-3-5-haiku")
    for name, sub in schema["properties"].items():
        assert sub, f"{name} simplified to an empty schema, which constrains nothing"
        assert "type" in sub or "enum" in sub, f"{name} has neither a type nor an enum"


def test_a_dict_valued_field_is_walked_so_no_ref_survives() -> None:
    """`additionalProperties` holds the value schema of a dict field; skipping it left a dangling $ref."""
    simplified = simplify_schema(WithDict.model_json_schema(), nullable_style="union")
    mapping = simplified["properties"]["mapping"]
    assert "$ref" not in str(mapping)
    assert mapping["additionalProperties"]["properties"]["date"]["type"] == "string"


def test_additional_properties_false_is_left_alone() -> None:
    """The boolean form is a constraint, not a sub-schema, and must survive unchanged."""
    simplified = simplify_schema(Sample.model_json_schema(), nullable_style="union")
    assert simplified.get("additionalProperties") in (False, None)


def test_a_ref_cycle_is_refused_rather_than_recursing() -> None:
    cyclic = {"type": "object", "properties": {"me": {"$ref": "#/$defs/Me"}},
              "$defs": {"Me": {"type": "object", "properties": {"me": {"$ref": "#/$defs/Me"}}}}}
    with pytest.raises(ValueError, match="too deep"):
        simplify_schema(cyclic, nullable_style="union")


def test_an_unresolvable_ref_is_refused() -> None:
    with pytest.raises(ValueError, match="unresolvable"):
        simplify_schema({"type": "object", "properties": {"x": {"$ref": "#/$defs/Missing"}}},
                        nullable_style="union")


def test_the_probe_schema_is_provider_ready() -> None:
    schema = probe_schema("vertex_ai/claude-3-5-haiku")
    assert schema["type"] == "object"
    assert set(schema["required"]) == set(ProbeExtraction.model_fields)
    assert schema["properties"]["change_type"]["enum"] == ["new", "amendment"]
    assert schema["properties"]["reference_number"]["type"] == ["string", "null"]


# =========================================================================== capability probing
def test_an_unknown_model_has_no_price() -> None:
    caps = probe_model("nonexistent_provider/definitely-not-a-model")
    assert caps.price_source == "none"
    assert caps.has_price is False
    assert caps.estimate_usd(1000, 100) is None


def test_price_overrides_are_used_when_litellm_has_none() -> None:
    caps = probe_model("nonexistent_provider/definitely-not-a-model", 1.0, 5.0)
    assert caps.price_source == "override"
    assert caps.estimate_usd(1_000_000, 1_000_000) == pytest.approx(6.0)


def test_a_model_litellm_knows_is_priced_from_litellm() -> None:
    """Read a real key out of the installed price map rather than hardcoding a model id."""
    import litellm

    known = next(k for k in litellm.model_cost if k.startswith("vertex_ai/claude"))
    caps = probe_model(known)
    assert caps.price_source == "litellm"
    assert caps.has_price
    assert caps.provider == "vertex_ai"


def test_vertex_gemini_is_priced_despite_being_absent_from_the_price_map() -> None:
    """Finding F14, verified: §5.6's `model in litellm.model_cost` is False for these; prices exist."""
    import litellm

    model = "vertex_ai/gemini-2.5-flash"
    assert model not in litellm.model_cost
    caps = probe_model(model)
    assert caps.price_source == "litellm"
    assert caps.has_price


@pytest.mark.parametrize(
    ("configured", "supported", "expected"),
    [
        ("auto", True, "native"),
        ("auto", False, "prompt"),
        ("native", False, "native"),
        ("prompt", True, "prompt"),
    ],
)
def test_structured_mode_resolution(configured: str, supported: bool, expected: str) -> None:
    caps = ModelCaps("m", "p", supported, False, None, None, "none")
    assert structured_mode(caps, configured) == expected


# =========================================================================== the request itself
class FakeMessage:
    def __init__(self, content: str) -> None:
        self.content = content


class FakeChoice:
    def __init__(self, content: str) -> None:
        self.message = FakeMessage(content)


class FakeUsage:
    prompt_tokens = 1200
    completion_tokens = 150
    cache_read_input_tokens = 900
    cache_creation_input_tokens = 0


class FakeResponse:
    def __init__(self, content: str, model: str = "vertex_ai/whatever-the-provider-used") -> None:
        self.choices = [FakeChoice(content)]
        self.usage = FakeUsage()
        self.model = model


VALID = '{"reference_number":"RBI/2026-27/00","effective_date":"2027-04-01","change_type":"amendment","applies_to":["payment aggregators"],"summary":"A test."}'


@pytest.fixture
def captured(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    box: dict[str, Any] = {}

    def fake_completion(**kwargs: Any) -> FakeResponse:
        box.update(kwargs)
        return FakeResponse(VALID)

    monkeypatch.setattr(client_module.litellm, "completion", fake_completion)
    monkeypatch.setattr(client_module.litellm, "completion_cost", lambda **_: 0.000123)
    return box


def make_call(**over: Any) -> tuple[dict[str, Any], Any]:
    defaults: dict[str, Any] = {
        "purpose": "probe",
        "model": "vertex_ai/claude-3-5-haiku",
        "system_text": "You extract.",
        "user_block": "A circular.",
        "schema": {"type": "object", "properties": {}},
    }
    return call_llm(**{**defaults, **over})


def test_native_mode_sends_a_json_schema_response_format(captured: dict[str, Any]) -> None:
    make_call(structured_output="native")
    assert captured["response_format"]["type"] == "json_schema"
    assert captured["response_format"]["json_schema"]["strict"] is True
    assert captured["response_format"]["json_schema"]["name"] == "probe"


def test_prompt_mode_puts_the_schema_in_the_system_block(captured: dict[str, Any]) -> None:
    make_call(structured_output="prompt")
    assert "response_format" not in captured
    system = captured["messages"][0]["content"]
    assert len(system) == 2
    assert "validates against this JSON schema" in system[1]["text"]


def test_no_vertex_parameters_are_ever_passed(captured: dict[str, Any]) -> None:
    """§5.6: LiteLLM reads project, region and credentials from the environment."""
    make_call()
    for forbidden in ("vertex_project", "vertex_location", "vertex_credentials", "api_key"):
        assert forbidden not in captured


def test_fallbacks_are_passed_only_when_configured(captured: dict[str, Any]) -> None:
    make_call()
    assert "fallbacks" not in captured
    captured.clear()
    make_call(fallbacks=("vertex_ai/other",))
    assert captured["fallbacks"] == ["vertex_ai/other"]


def test_usage_records_the_model_the_provider_actually_used(captured: dict[str, Any]) -> None:
    """With fallbacks configured, the requested model is not necessarily the one billed (§5.6)."""
    _, usage = make_call()
    assert usage.model == "vertex_ai/whatever-the-provider-used"
    assert usage.input_tokens == 1200
    assert usage.output_tokens == 150
    assert usage.cache_read_tokens == 900


def test_cost_comes_from_litellm_when_available(captured: dict[str, Any]) -> None:
    _, usage = make_call()
    assert usage.cost_usd == pytest.approx(0.000123)
    assert usage.cost_source == "litellm"


def test_cost_falls_back_to_the_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client_module.litellm, "completion", lambda **k: FakeResponse(VALID))
    monkeypatch.setattr(
        client_module.litellm, "completion_cost", lambda **_: (_ for _ in ()).throw(RuntimeError("no price"))
    )
    _, usage = make_call(
        model="nonexistent_provider/x",
        price_override_input_per_mtok=1.0,
        price_override_output_per_mtok=2.0,
    )
    assert usage.cost_source == "override"
    assert usage.cost_usd == pytest.approx(1200 / 1e6 * 1.0 + 150 / 1e6 * 2.0)


def test_an_unpriceable_call_reports_cost_source_none(monkeypatch: pytest.MonkeyPatch) -> None:
    """§5.6: this is what makes extract-llm stop — a budget cannot be enforced blind."""
    monkeypatch.setattr(client_module.litellm, "completion", lambda **k: FakeResponse(VALID))
    monkeypatch.setattr(
        client_module.litellm, "completion_cost", lambda **_: (_ for _ in ()).throw(RuntimeError("nope"))
    )
    _, usage = make_call(model="nonexistent_provider/x")
    assert usage.cost_source == "none"
    assert usage.cost_usd is None


def test_a_fenced_response_is_still_parsed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client_module.litellm, "completion", lambda **k: FakeResponse(f"```json\n{VALID}\n```"))
    monkeypatch.setattr(client_module.litellm, "completion_cost", lambda **_: 0.0)
    payload, _ = make_call()
    assert payload["change_type"] == "amendment"


def test_non_json_output_raises_schema_invalid(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client_module.litellm, "completion", lambda **k: FakeResponse("I cannot help."))
    monkeypatch.setattr(client_module.litellm, "completion_cost", lambda **_: 0.0)
    with pytest.raises(SchemaInvalid):
        make_call()


def test_a_json_array_is_not_accepted_as_an_object(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client_module.litellm, "completion", lambda **k: FakeResponse("[1, 2]"))
    monkeypatch.setattr(client_module.litellm, "completion_cost", lambda **_: 0.0)
    with pytest.raises(SchemaInvalid, match="expected a JSON object"):
        make_call()


# =========================================================================== the probe end to end
def test_the_probe_passes_on_a_valid_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client_module.litellm, "completion", lambda **k: FakeResponse(VALID))
    monkeypatch.setattr(client_module.litellm, "completion_cost", lambda **_: 0.000123)
    outcome = run_probe(model="vertex_ai/claude-3-5-haiku", document="A circular.")
    assert outcome.ok
    assert outcome.validated
    rendered = outcome.render()
    assert "RESULT               PASS" in rendered
    assert "structured mode" in rendered


def test_the_probe_fails_when_the_payload_does_not_validate(monkeypatch: pytest.MonkeyPatch) -> None:
    bad = '{"reference_number":"x","effective_date":null,"change_type":"MADE_UP","applies_to":[],"summary":"s"}'
    monkeypatch.setattr(client_module.litellm, "completion", lambda **k: FakeResponse(bad))
    monkeypatch.setattr(client_module.litellm, "completion_cost", lambda **_: 0.0)
    outcome = run_probe(model="vertex_ai/claude-3-5-haiku", document="A circular.")
    assert not outcome.ok
    assert outcome.validation_error is not None
    assert "RESULT               FAIL" in outcome.render()


def test_the_probe_reports_a_provider_error_without_raising(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(**_: Any) -> None:
        raise RuntimeError("403 Permission denied on resource")

    monkeypatch.setattr(client_module.litellm, "completion", boom)
    outcome = run_probe(model="vertex_ai/claude-3-5-haiku", document="x")
    assert not outcome.ok
    assert outcome.error is not None
    assert "Permission denied" in outcome.error


def test_the_probe_warns_when_the_model_has_no_price(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client_module.litellm, "completion", lambda **k: FakeResponse(VALID))
    monkeypatch.setattr(
        client_module.litellm, "completion_cost", lambda **_: (_ for _ in ()).throw(RuntimeError("nope"))
    )
    outcome = run_probe(model="nonexistent_provider/x", document="x")
    assert outcome.ok  # the payload validated
    assert "a budget" in outcome.render()  # but the operator is told extract-llm will refuse


def test_the_fixture_circular_exists_and_is_about_the_right_length(repo_root: object) -> None:
    from pathlib import Path

    from regthreads.extract.llm.probe import default_document

    text = default_document(Path(str(repo_root)))
    assert 150 <= len(text.split()) <= 350
    assert "RESERVE BANK OF INDIA" in text
    assert "not a real regulatory instrument" in text


# =========================================================================== degenerate provider responses
class EmptyResponse:
    """What a safety block or a truncated stream looks like: a response with no choices."""

    choices: list[object] = []
    usage = FakeUsage()
    model = "vertex_ai/whatever"


def test_a_response_with_no_choices_raises_llm_error_not_index_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(client_module.litellm, "completion", lambda **k: EmptyResponse())
    monkeypatch.setattr(client_module.litellm, "completion_cost", lambda **_: 0.0)
    with pytest.raises(LlmError, match="no choices"):
        make_call()


def test_the_probe_reports_a_no_choices_response_instead_of_raising(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """run_probe's docstring promises it never raises; an IndexError here broke that."""
    monkeypatch.setattr(client_module.litellm, "completion", lambda **k: EmptyResponse())
    monkeypatch.setattr(client_module.litellm, "completion_cost", lambda **_: 0.0)
    outcome = run_probe(model="vertex_ai/claude-3-5-haiku", document="x")
    assert not outcome.ok
    assert outcome.error is not None
    assert "no choices" in outcome.error


def test_a_message_with_null_content_is_handled(monkeypatch: pytest.MonkeyPatch) -> None:
    """Providers send content: null alongside a refusal or a tool call."""
    monkeypatch.setattr(client_module.litellm, "completion", lambda **k: FakeResponse(""))
    monkeypatch.setattr(client_module.litellm, "completion_cost", lambda **_: 0.0)
    with pytest.raises(SchemaInvalid):
        make_call()
