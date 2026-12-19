# llm-quota

[Documentation](https://avinashgbhosale.github.io/llm-quota/)

`llm-quota` is a lightweight Python library for enforcing LLM budgets across
users, tenants, and organizations. It supports USD cost, token, request, and
latency limits with sync and async APIs, and has **zero core dependencies**.

## Install

```bash
pip install llm-quota
pip install "llm-quota[redis,fastapi]"
pip install "llm-quota[flask,django]"
pip install "llm-quota[all]"
```

The Redis extra adds the Redis client. Framework extras add only their
respective frameworks.

## 30-second quickstart

```python
from llm_quota import QuotaGuard

guard = QuotaGuard()

with guard.limit("user:42", max_cost_usd=1.00, max_tokens=50_000) as quota:
    response = call_your_model()
    quota.record(response)

print(guard.get_usage("user:42"))
```

Use `async with` in async code. If a request fails before usage is recorded,
the reservation is released by default. Once usage has been recorded, it is
committed even if later application code raises.

## Core concepts

### Scopes and policies

A scope is a stable key such as `user:42`, `tenant:acme`, or `org:example`.
One reservation can be checked atomically against multiple scopes:

```python
from llm_quota import Policy, Scope

with guard.limit(
    scopes=[
        Scope("user:42", Policy(max_cost_usd=0.50)),
        Scope("org:example", Policy(max_cost_usd=20.00)),
    ]
) as quota:
    response = call_your_model()
    quota.record(response)
```

Policies can limit `max_cost_usd`, `max_tokens`, `max_input_tokens`,
`max_output_tokens`, `max_requests`, and `max_latency_ms`. A policy with no
limits is useful for count-only accounting and chargeback data.
Latency limits are observational: exceeding one emits a warning when configured
but never rejects a successful call.

### Windows and breach behavior

Windows accept durations such as `"30s"`, `"1h"`, `"1d"`, or `"session"` for
lifetime usage. `window_mode="fixed"` resets at a bucket boundary.
`window_mode="rolling"` uses an exact rolling window in `InMemoryStore`; the
Redis store uses a sliding-window counter approximation based on the current
and previous fixed buckets.

The default `on_exceed="raise"` raises `BudgetExceededError`. Use
`on_exceed="warn"` to record a soft breach and call `on_warning`, or
`on_exceed="fallback"` with `fallback_model="..."` to switch the model on a
soft breach. `warn_threshold` emits warning events as configured dimensions
approach their limit.

### Reservation and reconciliation

Capacity is reserved before the model call, atomically across all scopes.
When actual usage is available, `quota.record(response)` or
`quota.record_usage(...)` reconciles the reservation. The default reservation
counts one request. This avoids multiple concurrent calls all passing a
check before any usage is written.

### Decorators

Decorators create a fresh context for each call. A scope resolver receives the
decorated function's arguments:

```python
@guard.limit(lambda user_id: f"user:{user_id}", max_requests=100)
def answer(user_id: str, prompt: str):
    return call_your_model(prompt)
```

`auto_extract=True` (the default) extracts usage from a returned response.

### Pre-flight estimation

Provide a prompt and `max_completion_tokens` ceiling to reserve a worst-case
token amount before calling a model. `max_output_tokens` remains a policy limit
for accumulated usage. The default estimator uses four characters per token and
adds four tokens per chat message. A custom `token_counter(text)` can replace the
character heuristic:

```python
with guard.limit(
    "user:42",
    prompt=[{"role": "user", "content": "Summarize this report"}],
    max_completion_tokens=800,
    model="gpt-4o",
) as quota:
    response = call_your_model()
    quota.record(response)
```

Explicit `estimated_input_tokens`, `estimated_output_tokens`,
`estimated_tokens`, and `estimated_cost_usd` values take precedence over
derived estimates.

### Streaming

Wrap synchronous or asynchronous streams while the quota context is active.
Chunks pass through unchanged; observed partial usage is merged by maximum
per-field values, which handles cumulative output counters and usage fields
split across chunks.

```python
with guard.limit("user:42", prompt=prompt, max_completion_tokens=800) as quota:
    for chunk in quota.wrap_stream(model.stream(prompt)):
        print(chunk)
```

Use `wrap_astream` for async iterables. If no usage appears, the reservation is
charged conservatively by default. `on_missing_usage="chunks"` instead records
the yielded chunk count as output tokens.

### Redis multi-worker storage

```python
import redis
from llm_quota import QuotaGuard, RedisStore

store = RedisStore(redis.Redis.from_url("redis://localhost:6379/0"))
guard = QuotaGuard(store=store)
```

Redis Lua scripts make multi-scope reservations atomic across workers.
Reservations are reconciled or released when the call finishes. The in-memory
rolling window is exact; Redis rolling windows are approximate sliding-window
counters.

### Pricing overrides

Built-in model rates are reference values and can be overridden:

```python
from llm_quota import ModelPrice, PricingRegistry, QuotaGuard

pricing = PricingRegistry()
pricing.register(
    "my-model",
    ModelPrice(input_per_1m=0.20, output_per_1m=0.80),
)
guard = QuotaGuard(pricing=pricing)
```

`PricingRegistry.from_json(path)` also loads rates from a JSON file. Unknown
models do not receive an estimated cost unless a cost is supplied explicitly.

### Hooks and status

`on_warning(event)` receives soft-breach and threshold events.
`on_usage(event)` receives each committed usage record, including the scopes,
snapshots, chosen model, fallback status, and elapsed time. Neither hook is
called when a reservation is released.

```python
status = guard.status("user:42", policy)
print(status.remaining, status.exhausted, status.reset_in)
```

Use `await guard.astatus(...)` from async code.

## Framework integrations

### FastAPI / Starlette

Derive quota scopes from authenticated principals, such as a session identity
or verified token claim, rather than raw client headers. Only trust headers
when an upstream gateway sets them after authentication.

```python
from fastapi import FastAPI, Request
from llm_quota import Policy, QuotaGuard
from llm_quota.integrations.fastapi import get_quota, setup

app = FastAPI()
guard = QuotaGuard()
# Provided by authentication middleware or a dependency.
setup(
    app,
    guard,
    scope_fn=lambda request: f"user:{request.state.user.id}",
    policy=Policy(max_cost_usd=5),
)


@app.post("/chat")
async def chat(request: Request):
    quota = get_quota(request)
    response = await call_model()
    quota.record(response)
    return response
```

The middleware is pure ASGI and keeps the quota context open until a streaming
response body has finished. `quota_dependency(...)` is available for explicit
route-level dependency injection.

### Flask

```python
from flask import Flask, g
from llm_quota import QuotaGuard
from llm_quota.integrations.flask import FlaskQuota, current_quota

app = Flask(__name__)
# The authentication layer sets g.user for each request.
quota = FlaskQuota(
    QuotaGuard(),
    app,
    scope_fn=lambda request: f"user:{g.user.id}",
)


@app.post("/chat")
def chat():
    response = call_model()
    current_quota().record(response)
    return response
```

For route-level configuration, decorate views with `@quota.limit(...)`.

### Django

Add `"llm_quota.integrations.django.QuotaMiddleware"` to `MIDDLEWARE` and
configure `LLM_QUOTA` in settings:

```python
LLM_QUOTA = {
    "GUARD": guard,
    "SCOPE_FN": lambda request: f"user:{request.user.pk}",
    "POLICY": Policy(max_requests=500),
    "EXCLUDE_PATHS": ["/health"],
    "LIMIT_KWARGS": {},
}
```

Views access `request.llm_quota`. `quota_limit(...)` provides a view decorator.
`GUARD` and `SCOPE_FN` accept dotted import paths as well as objects.

All integrations return HTTP 429 with structured quota details and a
`Retry-After` header when the window provides a reset time.

## Why llm-quota

- Atomic multi-scope reservation before work begins.
- Shared cross-worker accounting with Redis.
- Stream accounting that reconciles observed usage and conservatively charges
  reservations when final usage is missing.
- Zero dependencies for the core library.

## Roadmap

- Loop and repeat detection.
- Concurrency and in-flight request limits.
- PostgreSQL store.
- OpenTelemetry metrics.

## License

MIT. See [LICENSE](LICENSE).
