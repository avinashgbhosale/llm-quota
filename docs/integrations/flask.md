# Flask

Install the `flask` extra. `FlaskQuota` can register app-wide quota handling
and exposes a route decorator for per-view configuration.

!!! warning "Use authenticated identity for scopes"
    `scope_fn` must derive keys from authenticated principals, such as a
    session identity or verified token claims. Never use raw client headers
    unless an upstream gateway sets them after authentication.

```python
from flask import Flask, g
from llm_quota import Policy, QuotaGuard
from llm_quota.integrations.flask import FlaskQuota, current_quota

app = Flask(__name__)
# The authentication layer sets g.user for each request.
quota = FlaskQuota(
    QuotaGuard(),
    app,
    scope_fn=lambda request: f"user:{g.user.id}",
    policy=Policy(max_cost_usd=5.00, max_requests=500),
    exclude_paths=("/health", "/metrics"),
)


@app.post("/chat")
def chat() -> dict[str, bool]:
    context = current_quota()
    context.record({"usage": {"input_tokens": 80, "output_tokens": 24}}, model="gpt-4o")
    return {"ok": True}
```

The app-wide mode opens the context in `before_request`, stores it as
`g.llm_quota`, and exits it during `teardown_request`. Excluded paths use
prefix matching. `current_quota()` returns the active context or `None`.

## Route-level decorator

`FlaskQuota.limit(scope_fn=None, **limit_kwargs)` creates a decorator. The
scope resolver defaults to the one passed to `FlaskQuota`; route keyword
arguments override app defaults.

```python
@app.post("/private/chat")
@quota.limit(
    scope_fn=lambda request: f"user:{g.user.id}",
    max_requests=30,
)
def private_chat() -> dict[str, bool]:
    context = current_quota()
    assert context is not None
    context.record_usage(input_tokens=10, output_tokens=5)
    return {"ok": True}
```

Use either app-wide handling or the route decorator for a request, not both,
to avoid reserving a request twice.

## HTTP 429 response

The registered error handler returns status 429 and a JSON body with `detail`,
`scope`, `dimension`, `limit`, `used`, `requested`, and `retry_after`. When
`retry_after` is available, it adds a `Retry-After` header rounded up to at
least one second.
