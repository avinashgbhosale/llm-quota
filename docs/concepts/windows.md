# Windows

`Policy.window` accepts a positive number of seconds or a duration string:

| Examples | Duration |
| --- | --- |
| `"30s"` | 30 seconds |
| `"5m"` | 5 minutes |
| `"1h"` | 1 hour |
| `"1d"` | 1 day |
| `"1w"` | 1 week |
| `"session"` | Lifetime usage |

The parser also accepts `"lifetime"`, `"forever"`, and `"none"` as lifetime
windows. `None` also means lifetime usage. A zero or negative duration is
invalid.

## Fixed windows

`window_mode="fixed"` is the default. The store groups usage into buckets
aligned to the duration, such as the current hour or day. Usage resets when
the next bucket begins.

## Rolling windows

With `window_mode="rolling"`, `InMemoryStore` uses exact timestamps and removes
entries older than the window.

`RedisStore` uses a sliding-window counter approximation. Let `elapsed` be the
time elapsed in the current fixed bucket:

```text
weight = 1 - elapsed / window
effective_used = current_bucket + previous_bucket * weight
```

The current bucket is counted fully and the previous bucket is weighted by its
remaining fraction. This keeps Redis accounting bounded while approximating a
continuous rolling window.
