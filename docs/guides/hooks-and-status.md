# Hooks and status

## Warning hook

`on_warning` receives `WarningEvent` objects for soft breaches, configured
`warn_threshold` crossings, and exceeded latency thresholds. The event
contains the scope, dimension, limit, used value, ratio, exceeded flag, and
optional retry delay.

## Usage hook

`on_usage` receives a `UsageEvent` after each successful commit. It includes
the tuple of scopes, final `Usage`, snapshots, model, fallback flag, and
elapsed time. The hook is not called when a reservation is released.

```python
import logging

from llm_quota import QuotaGuard, UsageEvent

logger = logging.getLogger(__name__)


def export_usage(event: UsageEvent) -> None:
    logger.info(
        "LLM usage committed",
        extra={
            "scopes": event.scopes,
            "model": event.model,
            "cost_usd": event.usage.cost_usd,
            "tokens": event.usage.effective_total_tokens,
            "elapsed_ms": event.elapsed_ms,
            "fell_back": event.fell_back,
        },
    )


guard = QuotaGuard(on_usage=export_usage)
```

Adapt the callback to forward these fields to the logging or metrics system
used by your application.

## Status API

`guard.status(scope, policy)` returns a `QuotaStatus` containing the current
`UsageSnapshot`, remaining values for configured cost/token/request limits,
whether any positive limit is exhausted, and `reset_in`. Latency is not a
remaining-budget dimension. Remaining values are clamped at zero.

```python
status = guard.status("tenant:acme", policy)
if status.exhausted:
    logger.warning("Quota exhausted for %s", status.scope)


async def report_async_status() -> None:
    async_status = await guard.astatus("tenant:acme", policy)
    print(async_status.remaining)
```

Use `on_warning` to observe threshold and soft-breach events, and `on_usage`
for committed usage records.
