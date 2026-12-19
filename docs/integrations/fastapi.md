# FastAPI and Starlette

Install the `fastapi` extra. `setup` always registers the quota exception
handler; when `scope_fn` is provided, it also installs pure ASGI middleware.
The middleware reserves one request for each HTTP request and keeps the quota
context open until a streaming response body finishes.

!!! warning "Use authenticated identity for scopes"
    `scope_fn` must derive keys from authenticated principals, such as a
    session identity or verified token claims. Never use raw client headers
    unless an upstream gateway sets them after authentication.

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
    policy=Policy(max_cost_usd=5.00, max_requests=500),
    exclude_paths=("/health", "/metrics"),
)


@app.post("/chat")
async def chat(request: Request) -> dict[str, object]:
    quota = get_quota(request)
    assert quota is not None
    response = {"usage": {"input_tokens": 80, "output_tokens": 24}}
    quota.record(response, model="gpt-4o")
    return {"ok": True}
```

The context is also available through `request.state.llm_quota`. Excluded paths
use prefix matching and pass through without opening a quota context.

## Route-level dependency

Use `quota_dependency` when quota scope and policy should be attached to a
specific route rather than installed app-wide:

```python
from fastapi import Depends, Request
from llm_quota.integrations.fastapi import quota_dependency

route_quota = quota_dependency(
    guard,
    scope_fn=lambda request: f"user:{request.state.user.id}",
    policy=Policy(max_requests=50),
)


@app.post("/private/chat")
async def private_chat(
    request: Request,
    quota=Depends(route_quota),
) -> dict[str, bool]:
    quota.record({"usage": {"input_tokens": 10, "output_tokens": 5}})
    return {"ok": True}
```

`quota_dependency` also accepts `scopes_fn` for multi-scope reservations.
Provide either `scope_fn` or `scopes_fn`.

## HTTP 429 response

Quota breaches return status 429 with a JSON body containing `detail`, `scope`,
`dimension`, `limit`, `used`, `requested`, and `retry_after`. For example:

```json
{
  "detail": "Quota exceeded for scope 'tenant:acme' on requests: used=10, requested=1, limit=10 (retry after 30.0s)",
  "scope": "tenant:acme",
  "dimension": "requests",
  "limit": 10,
  "used": 10,
  "requested": 1,
  "retry_after": 30.0
}
```

When `retry_after` is available, the response includes a `Retry-After` header
with the delay rounded up to at least one second.
