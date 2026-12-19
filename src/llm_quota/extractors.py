from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from llm_quota.types import Usage

UsageExtractor = Callable[[Any], Usage | None]


def _int_or_zero(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    return 0


def _extract_from_mapping(data: dict[str, Any], *, model: str | None = None) -> Usage | None:
    resolved_model = model or (data.get("model") if isinstance(data.get("model"), str) else None)
    usage_obj = data.get("usage") or data.get("usage_metadata") or data
    if not isinstance(usage_obj, dict):
        return None

    has_known_keys = any(
        k in usage_obj
        for k in (
            "prompt_tokens",
            "completion_tokens",
            "input_tokens",
            "output_tokens",
            "total_tokens",
            "cost_usd",
            "cache_read_input_tokens",
            "cache_creation_input_tokens",
        )
    )
    if not has_known_keys:
        return None

    input_tokens = _int_or_zero(
        usage_obj.get("input_tokens")
        if usage_obj.get("input_tokens") is not None
        else usage_obj.get("prompt_tokens", 0)
    )
    output_tokens = _int_or_zero(
        usage_obj.get("output_tokens")
        if usage_obj.get("output_tokens") is not None
        else usage_obj.get("completion_tokens", 0)
    )
    raw_total = usage_obj.get("total_tokens")
    total_tokens = _int_or_zero(raw_total) if raw_total is not None else None

    cached = 0
    if "cache_read_input_tokens" in usage_obj or "cache_creation_input_tokens" in usage_obj:
        cached = _int_or_zero(usage_obj.get("cache_read_input_tokens", 0))
        cache_creation = _int_or_zero(usage_obj.get("cache_creation_input_tokens", 0))
        input_tokens += cached + cache_creation
    else:
        prompt_details = (
            usage_obj.get("prompt_tokens_details") or usage_obj.get("input_tokens_details")
        )
        if isinstance(prompt_details, dict):
            cached = _int_or_zero(prompt_details.get("cached_tokens", 0))

    raw_cost = usage_obj.get("cost_usd")
    cost_usd = float(raw_cost) if isinstance(raw_cost, (int, float)) else None

    return Usage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=total_tokens,
        cached_input_tokens=cached,
        cost_usd=cost_usd,
        model=resolved_model,
    )


def extract_usage(
    response: Any,
    *,
    model: str | None = None,
    custom_extractors: Sequence[UsageExtractor] = (),
) -> Usage | None:
    """Extract Usage from OpenAI, Anthropic, LangChain/ChatNVIDIA, dict, or Usage objects."""
    if response is None:
        return None

    if isinstance(response, Usage):
        if model and response.model is None:
            return Usage(
                input_tokens=response.input_tokens,
                output_tokens=response.output_tokens,
                total_tokens=response.total_tokens,
                cached_input_tokens=response.cached_input_tokens,
                cost_usd=response.cost_usd,
                model=model,
                requests=response.requests,
                latency_ms=response.latency_ms,
            )
        return response

    for extractor in custom_extractors:
        extracted = extractor(response)
        if extracted is not None:
            return extracted

    if isinstance(response, dict):
        return _extract_from_mapping(response, model=model)

    # LangChain / ChatNVIDIA AIMessage (usage_metadata + response_metadata)
    usage_meta = getattr(response, "usage_metadata", None)
    if isinstance(usage_meta, dict):
        resp_meta = getattr(response, "response_metadata", None)
        meta_model: str | None = model
        if meta_model is None and isinstance(resp_meta, dict):
            raw_name = resp_meta.get("model_name") or resp_meta.get("model")
            if isinstance(raw_name, str):
                meta_model = raw_name
        return _extract_from_mapping(usage_meta, model=meta_model)

    # OpenAI / Anthropic / LiteLLM SDK response objects with `.usage` attribute
    usage_attr = getattr(response, "usage", None)
    if usage_attr is not None:
        resp_model = model
        if resp_model is None:
            raw_model = getattr(response, "model", None)
            if isinstance(raw_model, str):
                resp_model = raw_model

        if isinstance(usage_attr, dict):
            return _extract_from_mapping(usage_attr, model=resp_model)

        input_tokens = _int_or_zero(
            getattr(usage_attr, "input_tokens", None)
            if getattr(usage_attr, "input_tokens", None) is not None
            else getattr(usage_attr, "prompt_tokens", 0)
        )
        output_tokens = _int_or_zero(
            getattr(usage_attr, "output_tokens", None)
            if getattr(usage_attr, "output_tokens", None) is not None
            else getattr(usage_attr, "completion_tokens", 0)
        )
        raw_total = getattr(usage_attr, "total_tokens", None)
        total_tokens = _int_or_zero(raw_total) if raw_total is not None else None

        cached = 0
        has_anthropic_cache = hasattr(
            usage_attr, "cache_read_input_tokens"
        ) or hasattr(usage_attr, "cache_creation_input_tokens")
        if has_anthropic_cache:
            cached = _int_or_zero(getattr(usage_attr, "cache_read_input_tokens", 0))
            cache_creation = _int_or_zero(
                getattr(usage_attr, "cache_creation_input_tokens", 0)
            )
            input_tokens += cached + cache_creation
        else:
            details = getattr(usage_attr, "prompt_tokens_details", None) or getattr(
                usage_attr, "input_tokens_details", None
            )
            if details is not None:
                cached = _int_or_zero(getattr(details, "cached_tokens", 0))

        return Usage(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
            cached_input_tokens=cached,
            model=resp_model,
        )

    return None


def merge_usage_max(a: Usage | None, b: Usage | None) -> Usage | None:
    """Merge partial stream usage using the largest observed value per dimension."""
    if a is None:
        return b
    if b is None:
        return a
    totals = [value for value in (a.total_tokens, b.total_tokens) if value is not None]
    costs = [value for value in (a.cost_usd, b.cost_usd) if value is not None]
    return Usage(
        input_tokens=max(a.input_tokens, b.input_tokens),
        output_tokens=max(a.output_tokens, b.output_tokens),
        total_tokens=max(totals) if totals else None,
        cached_input_tokens=max(a.cached_input_tokens, b.cached_input_tokens),
        cost_usd=max(costs) if costs else None,
        model=b.model or a.model,
        requests=max(a.requests, b.requests),
        latency_ms=max(a.latency_ms, b.latency_ms),
    )
