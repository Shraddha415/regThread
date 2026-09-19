"""`regthreads llm probe` — one structured call, to find out what the configured model actually does.

§5.6: *"Phase 0 requires a passing probe for `LLM_MODEL` before any extraction code is written against
it; the same command with `--model` is how alternative models are screened."*

Reports provider, the model actually used, structured mode (native vs prompt), whether the payload
validated, cost source (litellm / override / none), prompt-cache support and latency.

Two deliberate limits, both from the pre-implementation audit:

* **It is a diagnostic, not a pipeline call.** No `budget.check()`, no `llm_calls` row. §3.2 reserves
  `purpose='probe'` but no section says anything writes it, and §12 Phase 0 builds neither `budget.py`
  nor `db/repo/llm.py` — so requiring either would make the Phase 0 task depend on Phase 2 (finding
  F20). The probe therefore needs no database at all, which is also what makes it runnable before
  `db upgrade`.
* **It validates against a throwaway schema.** `EXTRACTION_SCHEMA` and its prompt are Phase 2
  deliverables (finding F21). The schema below exists only to exercise JSON-schema mode end to end:
  a nullable string, an enum, an array and a required object.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from regthreads.extract.llm.caps import ModelCaps, probe_model, structured_mode
from regthreads.extract.llm.client import (
    LlmError,
    LlmUsage,
    call_llm,
    nullable_style_for,
    simplify_schema,
)
from regthreads.logging import get_logger

log = get_logger(__name__)

PROBE_SYSTEM_PROMPT = """\
You are the extraction component of RegThreads, a monitor of Indian financial regulation.
You receive one official document. Return ONLY the JSON object required by the schema.

- reference_number: the document's own top-level reference, verbatim, or null if there is none.
- effective_date: the date the obligations start, as YYYY-MM-DD, or null. Never invent a date.
- change_type: 'amendment' if it modifies an identified earlier document, otherwise 'new'.
- applies_to: the kinds of entity the document is addressed to, in your own short words.
- summary: one sentence, plain English, in your own words.
"""


class ProbeExtraction(BaseModel):
    """The throwaway schema. Shaped to exercise the parts of JSON-schema mode that break."""

    model_config = ConfigDict(extra="forbid")

    reference_number: str | None = Field(description="The document's own reference number, or null.")
    effective_date: str | None = Field(description="YYYY-MM-DD, or null.")
    change_type: Literal["new", "amendment"] = Field(description="Whether it modifies an earlier document.")
    applies_to: list[str] = Field(description="Kinds of entity the document addresses.")
    summary: str = Field(description="One sentence, plain English.")


def probe_schema(model: str) -> dict[str, object]:
    """`ProbeExtraction` as a provider-acceptable JSON schema."""
    return simplify_schema(
        ProbeExtraction.model_json_schema(), nullable_style=nullable_style_for(model)
    )


def _render_cost(usage: LlmUsage) -> str:
    if usage.cost_usd is None:
        return "UNKNOWN (no price for this model)"
    return f"${usage.cost_usd:.6f} ({usage.cost_source})"


@dataclass
class ProbeOutcome:
    """Everything the probe observed. `ok` is the only thing the Phase 0 DoD turns on."""

    model_requested: str
    ok: bool
    caps: ModelCaps | None = None
    usage: LlmUsage | None = None
    payload: dict[str, object] | None = None
    validated: bool = False
    validation_error: str | None = None
    error: str | None = None

    def render(self) -> str:
        lines = [f"model requested      {self.model_requested}"]
        if self.caps is not None:
            lines += [
                f"provider             {self.caps.provider or '(none — no / in the model string)'}",
                f"response_schema      {'supported' if self.caps.supports_response_schema else 'not supported'}",
                f"prompt caching       {'supported' if self.caps.supports_prompt_caching else 'not supported'}",
                f"price source         {self.caps.price_source}",
            ]
            if self.caps.has_price:
                lines.append(
                    f"price per Mtok       in ${(self.caps.input_price_per_token or 0) * 1e6:.3f} / "
                    f"out ${(self.caps.output_price_per_token or 0) * 1e6:.3f}"
                )
        if self.usage is not None:
            lines += [
                f"model actually used  {self.usage.model}",
                f"structured mode      {self.usage.structured_mode}",
                f"tokens               in {self.usage.input_tokens} / out {self.usage.output_tokens}"
                + (
                    f" / cache read {self.usage.cache_read_tokens}"
                    if self.usage.cache_read_tokens
                    else ""
                ),
                "cost                 " + _render_cost(self.usage),
                f"latency              {self.usage.latency_ms} ms",
            ]
        lines.append(f"payload validated    {'yes' if self.validated else 'no'}")
        if self.validation_error:
            lines.append(f"validation error     {self.validation_error}")
        if self.payload is not None:
            lines.append(f"payload              {self.payload}")
        if self.error:
            lines.append(f"ERROR                {self.error}")
        lines.append("")
        lines.append("RESULT               " + ("PASS" if self.ok else "FAIL"))
        if self.ok and self.usage is not None and self.usage.cost_source == "none":
            lines.append(
                "NOTE                 no price for this model. extract-llm will refuse to run: a budget\n"
                "                     cannot be enforced blind. Set LLM_PRICE_INPUT_PER_MTOK and\n"
                "                     LLM_PRICE_OUTPUT_PER_MTOK, or choose a model LiteLLM prices."
            )
        return "\n".join(lines)


def run_probe(
    *,
    model: str,
    document: str,
    structured_output: str = "auto",
    enable_prompt_cache: bool = True,
    timeout_s: int = 120,
    num_retries: int = 1,
    price_override_input_per_mtok: float | None = None,
    price_override_output_per_mtok: float | None = None,
) -> ProbeOutcome:
    """Send one structured request and report everything about it. Never raises."""
    outcome = ProbeOutcome(model_requested=model, ok=False)
    try:
        caps = probe_model(model, price_override_input_per_mtok, price_override_output_per_mtok)
    except Exception as exc:
        outcome.error = f"capability probe failed: {type(exc).__name__}: {exc}"
        return outcome
    outcome.caps = caps

    schema = probe_schema(model)
    log.info("llm_probe.calling", model=model, mode=structured_mode(caps, structured_output))
    try:
        payload, usage = call_llm(
            purpose="probe",
            model=model,
            system_text=PROBE_SYSTEM_PROMPT,
            user_block=document,
            schema=schema,
            temperature=0.0,
            max_output_tokens=400,
            timeout_s=timeout_s,
            num_retries=num_retries,
            enable_prompt_cache=enable_prompt_cache,
            structured_output=structured_output,
            price_override_input_per_mtok=price_override_input_per_mtok,
            price_override_output_per_mtok=price_override_output_per_mtok,
        )
    except LlmError as exc:
        outcome.error = str(exc)
        return outcome

    outcome.usage = usage
    outcome.payload = payload
    try:
        ProbeExtraction.model_validate(payload)
        outcome.validated = True
    except ValidationError as exc:
        outcome.validation_error = str(exc)[:400]

    # §12 Phase 0 DoD: "llm probe passes (validated JSON, cost resolved)".
    outcome.ok = outcome.validated
    return outcome


def default_document(repo_root: Path) -> str:
    """The ~200-word fixture circular §5.6 calls for (§9 never named a path; this one is it)."""
    return (repo_root / "tests" / "fixtures" / "llm" / "probe_circular.txt").read_text(encoding="utf-8")


def render_notes_block(outcome: ProbeOutcome, when: str) -> str:
    """A dated block for `docs/source-notes.md`, written only under `--write-notes` (finding F13)."""
    caps = outcome.caps
    usage = outcome.usage
    return "\n".join(
        [
            f"\n---\n\n## `llm probe` — {when}\n",
            "| Field | Value |",
            "|---|---|",
            f"| Model requested | `{outcome.model_requested}` |",
            f"| Provider | {caps.provider if caps else '—'} |",
            f"| Model used | `{usage.model}` |" if usage else "| Model used | — |",
            f"| Structured mode | {usage.structured_mode} |" if usage else "| Structured mode | — |",
            f"| response_schema support | {caps.supports_response_schema if caps else '—'} |",
            f"| Prompt caching | {caps.supports_prompt_caching if caps else '—'} |",
            f"| Cost source | {usage.cost_source if usage else (caps.price_source if caps else '—')} |",
            f"| Cost | {f'${usage.cost_usd:.6f}' if usage and usage.cost_usd is not None else 'unknown'} |",
            f"| Latency | {usage.latency_ms} ms |" if usage else "| Latency | — |",
            f"| Payload validated | {'yes' if outcome.validated else 'no'} |",
            f"| Result | **{'PASS' if outcome.ok else 'FAIL'}** |",
            f"| Error | {outcome.error or outcome.validation_error or ''} |",
            "",
        ]
    )
