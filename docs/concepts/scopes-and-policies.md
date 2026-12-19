# Scopes and policies

A **scope** identifies whose usage is being accounted for, such as
`user:42`, `tenant:acme`, or `org:example`. A `Scope` combines the key with a
`Policy`.

## Policy fields

`Policy` supports these limits:

| Field | Meaning |
| --- | --- |
| `max_cost_usd` | Maximum accumulated cost in USD. |
| `max_tokens` | Maximum accumulated total tokens. |
| `max_input_tokens` | Maximum input tokens. |
| `max_output_tokens` | Maximum output tokens. |
| `max_requests` | Maximum requests. |
| `max_latency_ms` | Latency threshold, reported observationally. |

Other fields are `window` (default `"1d"`), `window_mode` (default `"fixed"`),
`on_exceed` (default `"raise"`), `fallback_model`, and `warn_threshold`.
Limits default to `None`, meaning they are not enforced.

```python
from llm_quota import Policy, QuotaGuard, Scope

guard = QuotaGuard()
user_policy = Policy(max_cost_usd=0.50, max_requests=100, window="1d")
tenant_policy = Policy(max_cost_usd=20.00, window="1h")

with guard.limit(
    scopes=[
        Scope("user:42", user_policy),
        Scope("tenant:acme", tenant_policy),
    ]
) as quota:
    quota.record_usage(input_tokens=120, output_tokens=30, cost_usd=0.002)
```

## Multi-scope atomicity

The store checks and reserves every `Scope` in one operation. If any scope
using `on_exceed="raise"` cannot accept the reservation, the reservation is
rejected before any scope is charged. In-memory operations are protected by a
lock; Redis uses a Lua script for a single atomic multi-scope operation.

Pass either `scope=` with a policy (or individual limit arguments), or
`scopes=` with a sequence or resolver returning `Scope` objects.

## Count-only accounting

A policy with no configured limits is valid. The default reservation counts
one request, and committed usage can be collected for chargeback or reporting
without blocking calls:

```python
with guard.limit("tenant:acme") as quota:
    quota.record_usage(input_tokens=120, output_tokens=30)
```
