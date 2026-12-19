from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class ModelPrice:
    """Token pricing in USD per 1 million tokens."""

    input_per_1m: float
    output_per_1m: float
    cached_input_per_1m: float | None = None

    def calculate(
        self,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cached_input_tokens: int = 0,
    ) -> float:
        """Calculate cost in USD, applying the cached-input rate when configured."""
        billable_input = max(0, input_tokens - cached_input_tokens)
        cached_rate = (
            self.cached_input_per_1m if self.cached_input_per_1m is not None else self.input_per_1m
        )
        return (
            (billable_input * self.input_per_1m)
            + (cached_input_tokens * cached_rate)
            + (output_tokens * self.output_per_1m)
        ) / 1_000_000.0


# Representative reference rates (USD per 1M tokens). Users can override any entry.
DEFAULT_MODEL_PRICES: dict[str, ModelPrice] = {
    # OpenAI
    "gpt-4o": ModelPrice(input_per_1m=2.50, output_per_1m=10.00, cached_input_per_1m=1.25),
    "gpt-4o-mini": ModelPrice(input_per_1m=0.15, output_per_1m=0.60, cached_input_per_1m=0.075),
    "gpt-4.1": ModelPrice(input_per_1m=2.00, output_per_1m=8.00, cached_input_per_1m=0.50),
    "gpt-4.1-mini": ModelPrice(input_per_1m=0.40, output_per_1m=1.60, cached_input_per_1m=0.10),
    "gpt-4.1-nano": ModelPrice(input_per_1m=0.10, output_per_1m=0.40, cached_input_per_1m=0.025),
    "o3-mini": ModelPrice(input_per_1m=1.10, output_per_1m=4.40, cached_input_per_1m=0.55),
    "o4-mini": ModelPrice(input_per_1m=1.10, output_per_1m=4.40, cached_input_per_1m=0.275),
    # Anthropic
    "claude-3-5-sonnet": ModelPrice(
        input_per_1m=3.00, output_per_1m=15.00, cached_input_per_1m=0.30
    ),
    "claude-3-7-sonnet": ModelPrice(
        input_per_1m=3.00, output_per_1m=15.00, cached_input_per_1m=0.30
    ),
    "claude-sonnet-4": ModelPrice(input_per_1m=3.00, output_per_1m=15.00, cached_input_per_1m=0.30),
    "claude-3-5-haiku": ModelPrice(input_per_1m=0.80, output_per_1m=4.00, cached_input_per_1m=0.08),
    "claude-opus-4": ModelPrice(input_per_1m=15.00, output_per_1m=75.00, cached_input_per_1m=1.50),
    # Google Gemini
    "gemini-2.0-flash": ModelPrice(input_per_1m=0.10, output_per_1m=0.40),
    "gemini-2.5-flash": ModelPrice(input_per_1m=0.15, output_per_1m=0.60),
    "gemini-2.5-pro": ModelPrice(input_per_1m=1.25, output_per_1m=10.00),
    # NVIDIA / Open weights (reference hosted rates)
    "nvidia/llama-3.3-nemotron-super-49b": ModelPrice(input_per_1m=0.30, output_per_1m=0.80),
    "meta/llama-3.3-70b-instruct": ModelPrice(input_per_1m=0.40, output_per_1m=0.80),
}


class PricingRegistry:
    """Registry mapping model names (with prefix matching) to token pricing."""

    def __init__(
        self,
        prices: dict[str, ModelPrice] | None = None,
        *,
        include_defaults: bool = True,
    ) -> None:
        """Create a pricing registry, optionally seeded with the reference rates."""
        self._prices: dict[str, ModelPrice] = {}
        if include_defaults:
            self._prices.update(DEFAULT_MODEL_PRICES)
        if prices:
            for name, price in prices.items():
                self._prices[name.lower()] = price

    def register(self, model: str, price: ModelPrice) -> None:
        """Register or replace an exact model rate."""
        self._prices[model.lower()] = price

    def register_many(self, prices: dict[str, ModelPrice]) -> None:
        """Register or replace multiple model rates."""
        for name, price in prices.items():
            self._prices[name.lower()] = price

    def lookup(self, model: str) -> ModelPrice | None:
        """Find an exact rate or the longest matching model prefix."""
        key = model.lower().strip()
        if key in self._prices:
            return self._prices[key]

        # Match longest known prefix (e.g. 'gpt-4o-2024-08-06' -> 'gpt-4o')
        best_match: str | None = None
        for known in self._prices:
            if (
                key.startswith(known)
                and (len(key) == len(known) or key[len(known)] in {"-", ":", "@", "/"})
                and (best_match is None or len(known) > len(best_match))
            ):
                best_match = known
        return self._prices[best_match] if best_match is not None else None

    def calculate_cost(
        self,
        *,
        model: str,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cached_input_tokens: int = 0,
    ) -> float | None:
        """Calculate a model's cost, returning None when no rate matches."""
        price = self.lookup(model)
        if price is None:
            return None
        return price.calculate(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_input_tokens=cached_input_tokens,
        )

    @classmethod
    def from_json(
        cls,
        path: str | Path,
        *,
        include_defaults: bool = True,
    ) -> PricingRegistry:
        """Load model rates from a JSON object keyed by model name."""
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        prices = {
            name: ModelPrice(
                input_per_1m=float(entry["input_per_1m"]),
                output_per_1m=float(entry["output_per_1m"]),
                cached_input_per_1m=(
                    float(entry["cached_input_per_1m"])
                    if entry.get("cached_input_per_1m") is not None
                    else None
                ),
            )
            for name, entry in raw.items()
        }
        return cls(prices=prices, include_defaults=include_defaults)
