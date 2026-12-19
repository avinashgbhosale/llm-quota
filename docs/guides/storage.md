# Storage

## In-memory storage

`InMemoryStore` is the default. It is thread-safe within one process, supports
fixed and lifetime windows, and tracks rolling-window usage exactly. Its
state is local to that process; separate workers do not share quota usage.

```python
from llm_quota import InMemoryStore, QuotaGuard

guard = QuotaGuard(store=InMemoryStore())
```

## Redis storage

`RedisStore` uses atomic Lua scripts to reserve and reconcile usage across
workers. Install the `redis` extra and provide the client matching the API
you use:

=== "Synchronous"

    ```python
    import redis
    from llm_quota import QuotaGuard, RedisStore

    store = RedisStore(
        redis.Redis.from_url("redis://localhost:6379/0"),
        key_prefix="billing",
        reservation_ttl=300,
    )
    guard = QuotaGuard(store=store)
    ```

=== "Asynchronous"

    ```python
    import redis.asyncio
    from llm_quota import QuotaGuard, RedisStore

    store = RedisStore(
        async_client=redis.asyncio.Redis.from_url("redis://localhost:6379/0"),
        key_prefix="billing",
        reservation_ttl=300,
    )
    guard = QuotaGuard(store=store)
    ```

The constructor accepts a sync `client`, an `async_client`, or both. The
default key prefix is `"llm_quota"`. `reservation_ttl` defaults to 300 seconds
and controls expiry of pending reservation records. Window bucket keys use
their own window TTL.

Multi-scope reservation checks and increments happen in a single Lua
operation. In Redis rolling mode, usage is a sliding-window counter
approximation; see [Windows](../concepts/windows.md).

## Resetting usage

`guard.reset(scope)` and `await guard.areset(scope)` clear data for that exact
scope. A scope such as `tenant:1` does not clear a distinct scope
`tenant:1:agent`. Calling either method with no scope clears all usage for the
store's namespace.
