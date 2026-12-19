from __future__ import annotations

import json

from llm_quota import ModelPrice, PricingRegistry


def test_exact_and_prefix_lookup() -> None:
    registry = PricingRegistry()
    assert registry.lookup("gpt-4o-2024-08-06") == registry.lookup("gpt-4o")
    assert registry.lookup("gpt-4o-mini") != registry.lookup("gpt-4o")
    assert registry.lookup("not-a-model") is None


def test_cached_token_cost() -> None:
    price = ModelPrice(2.0, 8.0, 0.5)
    assert price.calculate(input_tokens=100, output_tokens=50, cached_input_tokens=40) == 0.00054


def test_from_json(tmp_path) -> None:
    path = tmp_path / "prices.json"
    path.write_text(
        json.dumps({"custom-model": {"input_per_1m": 1, "output_per_1m": 2}}),
        encoding="utf-8",
    )
    registry = PricingRegistry.from_json(path, include_defaults=False)
    assert registry.lookup("custom-model") == ModelPrice(1, 2)
    assert registry.lookup("gpt-4o") is None
