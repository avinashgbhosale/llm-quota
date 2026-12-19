# Getting started

Create a `QuotaGuard` once and use it to create a fresh quota context for each
operation.

## Synchronous calls

```python
from llm_quota import QuotaGuard

guard = QuotaGuard()

with guard.limit("user:42", max_cost_usd=0.50, max_requests=20) as quota:
    response = {
        "model": "gpt-4o",
        "usage": {"input_tokens": 40, "output_tokens": 12},
    }
    quota.record(response)
```

When a response object contains supported usage data, `record` extracts it and
calculates a cost when its model has a registered price. Pass `model=` to
`record` to override or supply the model name.

## Asynchronous calls

Use `async with` with async application code. The store's async methods are
used for reservation and reconciliation.

```python
async def answer(user_id: str) -> None:
    async with guard.limit(user_id, max_requests=10) as quota:
        response = {
            "usage": {"input_tokens": 25, "output_tokens": 8},
        }
        quota.record(response)
```

## Decorators

`guard.limit` also returns a decorator. A callable scope receives the
decorated function's arguments. With the default `auto_extract=True`, usage is
extracted from the function's return value.

```python
@guard.limit(lambda user_id, prompt: f"user:{user_id}", max_requests=100)
def answer(user_id: str, prompt: str) -> dict[str, object]:
    return {"usage": {"input_tokens": len(prompt), "output_tokens": 6}}


result = answer("42", "Summarize this report")
```

Set `auto_extract=False` if the function records usage itself or returns a
value without usage metadata.

## Recording usage

Use `record` for SDK responses, dictionaries, or `Usage` instances:

```python
with guard.limit("user:42") as quota:
    quota.record(
        {"usage": {"input_tokens": 100, "output_tokens": 30}},
        model="gpt-4o",
    )
```

Use `record_usage` when the application has token counts or cost directly:

```python
with guard.limit("user:42") as quota:
    quota.record_usage(
        input_tokens=100,
        output_tokens=30,
        cached_input_tokens=20,
        cost_usd=0.0004,
        model="gpt-4o",
    )
```

## Reading usage and status

`get_usage` returns the current `UsageSnapshot` for a scope. `status` also
computes remaining configured limits and whether any positive limit is
exhausted.

```python
from llm_quota import Policy

policy = Policy(max_requests=10, max_cost_usd=2.00)
snapshot = guard.get_usage("user:42", policy)
current = guard.status("user:42", policy)

print(snapshot.requests)
print(current.remaining)
print(current.exhausted, current.reset_in)
```

Use `await guard.aget_usage(...)` and `await guard.astatus(...)` from async code.
See [Scopes and policies](concepts/scopes-and-policies.md) for policy fields
and [Hooks and status](guides/hooks-and-status.md) for status and event details.
