# llm-quota

`llm-quota` is a lightweight Python library for enforcing LLM budgets across
users, tenants, and organizations. Reserve capacity before a model call, then
reconcile the reservation with reported usage.

## Features

- Limits for USD cost, total/input/output tokens, requests, and latency.
- Atomic reservations across multiple scopes.
- In-memory storage or shared Redis storage for multi-worker deployments.
- Sync, async, decorator, and streaming APIs.
- Usage extraction and pricing for common response shapes.
- Optional FastAPI, Flask, and Django integrations.
- Zero dependencies for the core package.

## Install

```bash
pip install llm-quota
pip install "llm-quota[redis]"
pip install "llm-quota[fastapi]"
pip install "llm-quota[flask,django]"
pip install "llm-quota[all]"
pip install "llm-quota[docs]"
```

The core installation needs no third-party runtime dependencies. Install
framework and storage extras only for the integrations you use.

## 30-second quickstart

```python
from llm_quota import QuotaGuard

guard = QuotaGuard()

with guard.limit("user:42", max_cost_usd=1.00, max_tokens=50_000) as quota:
    response = {
        "model": "gpt-4o",
        "usage": {"input_tokens": 20, "output_tokens": 10, "total_tokens": 30},
    }
    quota.record(response)

usage = guard.get_usage("user:42")
print(usage.cost_usd, usage.tokens)
```

The response above is a local dictionary; no model client or network call is
needed to use the quota API.

## Why reservations?

Checking only previously committed usage is unsafe under concurrency: several
requests can all pass before any of them records its usage. A reservation
accounts for each in-flight request before work starts. The store checks and
adds that reservation atomically across all requested scopes. On completion,
actual usage replaces the estimate; a request that fails before recording usage
releases its reservation by default.

See [Reservations](concepts/reservations.md) for the lifecycle and
[Getting started](getting-started.md) for sync, async, and decorator examples.
