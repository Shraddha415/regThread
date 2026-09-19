"""The one place RegThreads calls an LLM (§5.6).

Everything goes through `litellm.completion()` here, so the model is a config string and moving between
Claude on Vertex, Gemini on Vertex, the Anthropic API or anything else LiteLLM speaks is a `.env`
change, not a code change (A-6, §13.4-7).

The code passes **no** provider parameters: `vertex_project`, `vertex_location` and `vertex_credentials`
are read by LiteLLM from the process environment, and application code never touches them (§5.6).
`settings.load_dotenv_into_environ()` is what puts them there for a host-side run.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import Any, Literal

import litellm

from regthreads.extract.llm.caps import ModelCaps, StructuredMode, probe_model, structured_mode
from regthreads.logging import get_logger

log = get_logger(__name__)

CostSource = Literal["litellm", "override", "none"]

#: §5.6: keywords a simplified schema keeps. Everything else is dropped — providers reject or silently
#: mishandle the rest, and Pydantic is what actually enforces the contract.
_KEPT_KEYWORDS = frozenset(
    {"type", "enum", "required", "properties", "items", "additionalProperties", "description"}
)

_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL)


class LlmError(RuntimeError):
    """The provider call failed, or its output could not be parsed."""


class SchemaInvalid(LlmError):
    """The model returned something that is not the requested JSON object."""


def strip_code_fences(text: str) -> str:
    """Remove a ```json fence. Models in prompt-schema mode add one even when told not to."""
    match = _FENCE_RE.match(text)
    return match.group(1) if match else text.strip()


def nullable_style_for(model: str) -> Literal["union", "flag"]:
    """How this model's provider wants an optional field expressed (§5.6).

    Anthropic-family schemas take `{"type": ["string", "null"]}`; Gemini takes `{"type": "string",
    "nullable": true}`. §5.6 marks this VERIFY per provider, and `regthreads llm probe` is where it gets
    settled — the probe reports which style it sent and whether the payload validated.
    """
    lowered = model.lower()
    if "gemini" in lowered:
        return "flag"
    return "union"


def simplify_schema(schema: dict[str, Any], *, nullable_style: Literal["union", "flag"]) -> dict[str, Any]:
    """Inline `$defs`, keep only the keywords providers accept, and normalise nullable unions (§5.6)."""
    defs: dict[str, Any] = {**schema.get("$defs", {}), **schema.get("definitions", {})}

    def walk(node: Any, depth: int = 0) -> Any:
        if depth > 32:  # a $ref cycle would otherwise recurse forever
            raise ValueError("schema nesting is too deep; check for a $ref cycle")
        if isinstance(node, list):
            return [walk(item, depth + 1) for item in node]
        if not isinstance(node, dict):
            return node

        if "$ref" in node:
            name = str(node["$ref"]).rsplit("/", 1)[-1]
            if name not in defs:
                raise ValueError(f"unresolvable $ref: {node['$ref']}")
            merged = {**defs[name], **{k: v for k, v in node.items() if k != "$ref"}}
            return walk(merged, depth + 1)

        # anyOf/oneOf carrying a null branch is how Pydantic renders `X | None`.
        for key in ("anyOf", "oneOf"):
            if key in node:
                branches = [b for b in node[key] if b.get("type") != "null"]
                nullable = len(branches) < len(node[key])
                if len(branches) == 1:
                    collapsed = {**branches[0], **{k: v for k, v in node.items() if k not in (key, "title")}}
                    result = walk(collapsed, depth + 1)
                    return _apply_nullable(result, nullable, nullable_style)
                # A genuine union of two or more real types cannot be expressed in the keyword set §5.6
                # allows, so there is nothing honest to emit. The first version rebuilt the node with an
                # "anyOf" key that the keyword filter below then dropped, leaving `{}` — a field the
                # provider is free to fill with anything, still listed in `required`. Refuse instead:
                # a hard stop when the schema is built is far cheaper than an unconstrained field
                # discovered in extraction output.
                raise ValueError(
                    f"unsupported union of {len(branches)} non-null branches; §5.6's simplified schema "
                    "keeps only type/enum/required/properties/items/additionalProperties/description"
                )

        out: dict[str, Any] = {}
        for key, value in node.items():
            if key not in _KEPT_KEYWORDS:
                continue
            if key == "properties" and isinstance(value, dict):
                out[key] = {name: walk(sub, depth + 1) for name, sub in value.items()}
            elif key == "items":
                out[key] = walk(value, depth + 1)
            elif key == "additionalProperties" and isinstance(value, dict):
                # A dict-valued field (`dict[str, Model]`) puts its value schema here. Skipping it left
                # a `$ref` dangling after `$defs` was dropped, and leaked the keywords we filter out.
                out[key] = walk(value, depth + 1)
            elif key == "type" and isinstance(value, list):
                concrete = [t for t in value if t != "null"]
                out = _apply_nullable(
                    {**out, "type": concrete[0] if len(concrete) == 1 else concrete},
                    "null" in value,
                    nullable_style,
                )
            else:
                out[key] = value
        return out

    return dict(walk(schema))


def _apply_nullable(
    node: dict[str, Any], nullable: bool, style: Literal["union", "flag"]
) -> dict[str, Any]:
    if not nullable:
        return node
    if style == "flag":
        return {**node, "nullable": True}
    kind = node.get("type")
    if isinstance(kind, str):
        return {**node, "type": [kind, "null"]}
    if isinstance(kind, list) and "null" not in kind:
        return {**node, "type": [*kind, "null"]}
    return node


@dataclass(frozen=True)
class LlmUsage:
    """Everything `llm_calls` needs about one request (§3.2)."""

    model: str
    provider: str
    mode: str
    structured_mode: StructuredMode
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    cost_usd: float | None
    cost_source: CostSource
    latency_ms: int
    status: str = "ok"


def _token_counts(response: Any) -> tuple[int, int, int, int]:
    """Prompt/completion/cache-read/cache-write tokens, best effort across providers (§5.6)."""
    usage = getattr(response, "usage", None)
    if usage is None:
        return 0, 0, 0, 0

    def field(name: str, default: int = 0) -> int:
        value = getattr(usage, name, None)
        if value is None and isinstance(usage, dict):
            value = usage.get(name)
        return int(value) if isinstance(value, (int, float)) else default

    prompt = field("prompt_tokens")
    completion = field("completion_tokens")
    cache_read = field("cache_read_input_tokens")
    cache_write = field("cache_creation_input_tokens")
    details = getattr(usage, "prompt_tokens_details", None)
    if not cache_read and details is not None:
        cached = getattr(details, "cached_tokens", None)
        if isinstance(cached, (int, float)):
            cache_read = int(cached)
    return prompt, completion, cache_read, cache_write


def resolve_cost(response: Any, caps: ModelCaps) -> tuple[float | None, CostSource]:
    """Cost of one completed call (§5.6).

    Order: LiteLLM's own `completion_cost`, then the `LLM_PRICE_*` overrides already resolved into
    `caps`, then nothing. A `None` cost with source `'none'` is what makes `extract-llm` stop — a budget
    cannot be enforced blind.
    """
    try:
        cost = litellm.completion_cost(completion_response=response)
        if cost is not None:
            return float(cost), "litellm"
    except Exception as exc:
        log.info("llm.completion_cost_failed", model=caps.model, error=str(exc)[:200])

    if caps.price_source == "override":
        prompt, completion, _, _ = _token_counts(response)
        estimate = caps.estimate_usd(prompt, completion)
        if estimate is not None:
            return estimate, "override"
    return None, "none"


def call_llm(
    *,
    purpose: str,
    model: str,
    system_text: str,
    user_block: str,
    schema: dict[str, Any] | None,
    temperature: float = 0.0,
    max_output_tokens: int = 1200,
    timeout_s: int = 120,
    num_retries: int = 3,
    fallbacks: tuple[str, ...] = (),
    enable_prompt_cache: bool = True,
    structured_output: str = "auto",
    price_override_input_per_mtok: float | None = None,
    price_override_output_per_mtok: float | None = None,
) -> tuple[dict[str, Any], LlmUsage]:
    """One structured completion. Returns the parsed payload and what it cost (§5.6).

    Callers validate the payload with Pydantic regardless of the structured mode used: native schema
    enforcement is an optimisation, never the guarantee.
    """
    caps = probe_model(model, price_override_input_per_mtok, price_override_output_per_mtok)
    mode = structured_mode(caps, structured_output)

    system_content: list[dict[str, Any]] = [{"type": "text", "text": system_text}]
    if enable_prompt_cache and caps.supports_prompt_caching:
        # Providers without caching ignore the marker; §5.6 treats it as best effort.
        system_content[0]["cache_control"] = {"type": "ephemeral"}
    if mode == "prompt" and schema is not None:
        system_content.append(
            {
                "type": "text",
                "text": "Return ONLY a JSON object that validates against this JSON schema:\n"
                + json.dumps(schema),
            }
        )

    kwargs: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_content},
            {"role": "user", "content": user_block},
        ],
        "temperature": temperature,
        "max_tokens": max_output_tokens,
        "timeout": timeout_s,
        "num_retries": num_retries,
    }
    if fallbacks:
        kwargs["fallbacks"] = list(fallbacks)
    if mode == "native" and schema is not None:
        kwargs["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": purpose, "schema": schema, "strict": True},
        }

    started = time.monotonic()
    try:
        response = litellm.completion(**kwargs)
    except Exception as exc:
        raise LlmError(f"{model}: {type(exc).__name__}: {exc}") from exc
    latency_ms = int((time.monotonic() - started) * 1000)

    choices = getattr(response, "choices", None) or []
    if not choices:
        # Providers do return this: a safety block, a filtered completion, a truncated stream. An
        # IndexError here escapes run_probe, whose docstring promises it never raises.
        raise LlmError(f"{model}: provider returned no choices")
    message = getattr(choices[0], "message", None)
    content = (getattr(message, "content", None) or "") if message is not None else ""
    try:
        payload = json.loads(strip_code_fences(content))
    except json.JSONDecodeError as exc:
        raise SchemaInvalid(f"{model} returned non-JSON: {content[:300]!r}") from exc
    if not isinstance(payload, dict):
        raise SchemaInvalid(f"{model} returned {type(payload).__name__}, expected a JSON object")

    prompt_tokens, completion_tokens, cache_read, cache_write = _token_counts(response)
    cost, cost_source = resolve_cost(response, caps)
    # §5.6: `llm_calls.model` records the model actually used, which fallbacks may have changed.
    actual_model = getattr(response, "model", None) or model

    return payload, LlmUsage(
        model=str(actual_model),
        provider=caps.provider,
        mode="sync",
        structured_mode=mode,
        input_tokens=prompt_tokens,
        output_tokens=completion_tokens,
        cache_read_tokens=cache_read,
        cache_write_tokens=cache_write,
        cost_usd=cost,
        cost_source=cost_source,
        latency_ms=latency_ms,
    )
