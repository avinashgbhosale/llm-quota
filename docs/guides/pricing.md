# Pricing

`PricingRegistry` maps model names to `ModelPrice` values. Rates are expressed
in USD per one million tokens. A registry includes the package's reference
rates by default; register an exact override or construct a registry with
`include_defaults=False`.

```python
from llm_quota import ModelPrice, PricingRegistry, QuotaGuard

pricing = PricingRegistry()
pricing.register(
    "my-model",
    ModelPrice(
        input_per_1m=0.20,
        output_per_1m=0.80,
        cached_input_per_1m=0.05,
    ),
)
guard = QuotaGuard(pricing=pricing)
```

`register_many` accepts a dictionary of model names to `ModelPrice` objects.
`lookup` first checks an exact name, then the longest registered prefix when
the remaining model name starts with `-`, `:`, `@`, or `/`. For example,
`gpt-4o-2024-08-06` matches `gpt-4o`.

## JSON rates

`PricingRegistry.from_json(path)` reads a JSON object keyed by model name:

```json
{
  "custom-model": {
    "input_per_1m": 0.2,
    "output_per_1m": 0.8,
    "cached_input_per_1m": 0.05
  }
}
```

`cached_input_per_1m` is optional. When omitted, cached input uses the regular
input rate.

## Cached tokens

Cost calculation bills non-cached input at `input_per_1m`, cached input at
`cached_input_per_1m` (or the regular input rate), and output at
`output_per_1m`. Unknown model names return no calculated cost.

For Anthropic usage, cache-read and cache-creation token fields are included
in extracted `input_tokens`; cache-read tokens are also exposed as
`cached_input_tokens`. The pricing calculation subtracts the cached count
from total input before applying the ordinary input rate, so only cache-read
tokens receive the cached rate; cache-creation tokens remain at the regular
input rate.
