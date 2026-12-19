# Breach behavior

`Policy.on_exceed` controls quota breaches:

- **`"raise"`** (default): reject the reservation with
  `BudgetExceededError`.
- **`"warn"`**: allow the reservation and emit a `WarningEvent` through
  `on_warning` when the hook is configured.
- **`"fallback"`**: allow the reservation and use `fallback_model` as the
  context model. A fallback model is required for this action.

`warn_threshold` is a fraction between 0 and 1. After a commit, configured
dimensions with positive limits at or above that fraction emit warning events.

## Latency is observational

`max_latency_ms` does not reject a call after it has completed. If successful
context exit exceeds the threshold, the guard emits an exceeded
`WarningEvent` for `latency_ms` through `on_warning`, regardless of
`on_exceed`.

## `BudgetExceededError`

The exception exposes:

- `scope`: the breached scope key.
- `dimension`: one of `cost_usd`, `tokens`, `input_tokens`, `output_tokens`,
  `requests`, or `latency_ms`.
- `limit`: configured limit.
- `used`: usage already recorded.
- `requested`: amount being reserved.
- `retry_after`: seconds until the current window resets, or `None` when no
  reset delay is available.

The HTTP integrations return status 429 and include `Retry-After` when
`retry_after` is available.
