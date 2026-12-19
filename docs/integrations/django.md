# Django

Install the `django` extra and add the middleware to `MIDDLEWARE`. Configure
the guard, scope resolver, policy, exclusions, and limit arguments in
`LLM_QUOTA`. Place `QuotaMiddleware` after Django's `AuthenticationMiddleware`
so `request.user` is available.

!!! warning "Use authenticated identity for scopes"
    `scope_fn` must derive keys from authenticated principals, such as a
    session identity or verified token claims. Never use raw client headers
    unless an upstream gateway sets them after authentication.

```python
from llm_quota import Policy, QuotaGuard

LLM_QUOTA = {
    "GUARD": QuotaGuard(),
    "SCOPE_FN": lambda request: f"user:{request.user.pk}",
    "POLICY": Policy(max_cost_usd=5.00, max_requests=500),
    "EXCLUDE_PATHS": ["/health", "/metrics"],
    "LIMIT_KWARGS": {},
}

MIDDLEWARE = [
    # Other middleware...
    "llm_quota.integrations.django.QuotaMiddleware",
]
```

`GUARD`, `SCOPE_FN`, and `POLICY` may also be dotted import paths. Dotted
paths are imported lazily and cached. The middleware is synchronous and counts
one request for each included path.

```python
from django.http import JsonResponse


def chat(request):
    request.llm_quota.record_usage(input_tokens=80, output_tokens=24)
    return JsonResponse({"ok": True})
```

## View decorator

`quota_limit` uses settings defaults and can override the scope resolver,
guard, and limit arguments for a view:

```python
from django.http import JsonResponse
from llm_quota.integrations.django import quota_limit


@quota_limit(
    scope_fn=lambda request: f"user:{request.user.pk}",
    max_requests=30,
)
def private_chat(request):
    request.llm_quota.record_usage(input_tokens=10, output_tokens=5)
    return JsonResponse({"ok": True})
```

The middleware and decorator expose the active context on `request.llm_quota`.
Excluded paths use prefix matching. A quota breach from reservation or a view
is converted into an HTTP 429 JSON response.

## HTTP 429 response

The response body contains `detail`, `scope`, `dimension`, `limit`, `used`,
`requested`, and `retry_after`. A `Retry-After` header is included when the
window has a reset delay and is rounded up to at least one second.
