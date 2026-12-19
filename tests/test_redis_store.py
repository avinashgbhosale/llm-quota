from __future__ import annotations

import os

import fakeredis
import pytest

from llm_quota import (
    BudgetExceededError,
    Policy,
    QuotaGuard,
    RedisStore,
    Reservation,
    Scope,
    Usage,
)


class Clock:
    def __init__(self, value: float = 0) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value


def _sync_store():
    client = fakeredis.FakeRedis(decode_responses=True)
    return RedisStore(client, key_prefix="test-quota"), client


def test_redis_reserve_commit_release_multiscope_and_reset() -> None:
    store, client = _sync_store()
    guard = QuotaGuard(store=store)
    with guard.limit(scope="one", max_requests=5) as ctx:
        ctx.record_usage(input_tokens=4, output_tokens=3)
    assert guard.get_usage("one", Policy(max_requests=5)).tokens == 7

    with pytest.raises(RuntimeError), guard.limit(scope="released", estimated_tokens=10):
        raise RuntimeError
    assert guard.get_usage("released").tokens == 0

    with (
        pytest.raises(BudgetExceededError),
        guard.limit(
            scopes=[
                Scope("multi-a", Policy(max_requests=2)),
                Scope("multi-b", Policy(max_requests=0)),
            ]
        ),
    ):
        pass
    assert guard.get_usage("multi-a").requests == 0

    client.flushdb()
    with guard.limit(scope="one", max_requests=1):
        pass
    guard.reset("one")
    assert guard.get_usage("one", Policy(max_requests=1)).requests == 0


def test_redis_scoped_reset_escapes_globs_and_scope_prefixes() -> None:
    client = fakeredis.FakeRedis(decode_responses=True)
    guard = QuotaGuard(store=RedisStore(client, key_prefix="scoped-reset"))
    for scope in ("tenant:1", "tenant:1:agent", "tenant:*", "tenant:other"):
        with guard.limit(scope):
            pass

    guard.reset("tenant:1")
    assert guard.get_usage("tenant:1").requests == 0
    assert guard.get_usage("tenant:1:agent").requests == 1

    guard.reset("tenant:*")
    assert guard.get_usage("tenant:*").requests == 0
    assert guard.get_usage("tenant:other").requests == 1


def test_redis_soft_breach_and_status() -> None:
    store, _ = _sync_store()
    events = []
    guard = QuotaGuard(store=store, on_warning=events.append)
    with guard.limit(scope="soft", max_requests=1):
        pass
    with guard.limit(scope="soft", max_requests=1, on_exceed="warn") as ctx:
        assert ctx.soft_breaches
    assert events
    status = guard.status("soft", Policy(max_requests=1))
    assert status.exhausted
    assert status.remaining["requests"] == 0

    with guard.limit(scope="fallback", max_requests=1):
        pass
    with guard.limit(
        scope="fallback",
        max_requests=1,
        on_exceed="fallback",
        fallback_model="backup",
    ) as context:
        assert context.model == "backup"
        assert context.fell_back


def test_redis_sliding_window_weight() -> None:
    clock = Clock(4)
    client = fakeredis.FakeRedis(decode_responses=True)
    store = RedisStore(client, key_prefix="rolling", clock=clock)
    policy = Policy(max_tokens=100, window=10, window_mode="rolling")
    result = store.reserve([Scope("s", policy)], Reservation(tokens=10))
    assert result.allowed and result.reservation_id
    store.commit(result.reservation_id, Usage(input_tokens=10, output_tokens=0))
    clock.value = 15
    snapshot = store.get_usage("s", policy)
    assert snapshot.tokens == 5
    under_limit = store.reserve(
        [Scope("s", Policy(max_tokens=14, window=10, window_mode="rolling"))],
        Reservation(tokens=10),
    )
    assert under_limit.allowed is False
    assert under_limit.breach is not None and under_limit.breach.used == 5
    next_result = store.reserve([Scope("s", policy)], Reservation(tokens=95))
    assert next_result.allowed is True


def test_commit_does_not_recreate_expired_bucket() -> None:
    client = fakeredis.FakeRedis(decode_responses=True)
    clock = Clock()
    store = RedisStore(client, key_prefix="expired", clock=clock)
    policy = Policy(window=10)
    scope = Scope("expired", policy)
    key = store._bucket_key_and_reset("expired", policy, clock.value)[0]

    result = store.reserve([scope], Reservation(requests=1))
    assert result.reservation_id is not None
    client.delete(key)

    snapshots = store.commit(result.reservation_id, Usage(requests=1))

    assert client.exists(key) == 0
    assert snapshots["expired"].requests == 0


@pytest.mark.asyncio
async def test_redis_async_reserve_commit_and_usage() -> None:
    client = fakeredis.FakeAsyncRedis(decode_responses=True)
    store = RedisStore(async_client=client, key_prefix="async-quota")
    guard = QuotaGuard(store=store)
    async with guard.limit(scope="async", max_requests=2) as ctx:
        ctx.record_usage(input_tokens=2, output_tokens=1)
    snapshot = await guard.aget_usage("async", Policy(max_requests=2))
    assert snapshot.tokens == 3


@pytest.mark.asyncio
async def test_redis_async_multi_scope_soft_breach_release_reset_and_rolling() -> None:
    client = fakeredis.FakeAsyncRedis(decode_responses=True)
    store = RedisStore(async_client=client, key_prefix="async-full")
    guard = QuotaGuard(store=store)

    with pytest.raises(RuntimeError):
        async with guard.limit(scope="released", estimated_tokens=9):
            raise RuntimeError
    assert (await guard.aget_usage("released")).tokens == 0

    with pytest.raises(BudgetExceededError):
        async with guard.limit(
            scopes=[
                Scope("first", Policy(max_requests=2)),
                Scope("second", Policy(max_requests=0)),
            ]
        ):
            pass
    assert (await guard.aget_usage("first")).requests == 0

    async with guard.limit(scope="soft", max_requests=1):
        pass
    async with guard.limit(scope="soft", max_requests=1, on_exceed="warn") as context:
        assert context.soft_breaches
    assert (await guard.astatus("soft", Policy(max_requests=1))).exhausted

    async with guard.limit(scope="fallback", max_requests=1):
        pass
    async with guard.limit(
        scope="fallback",
        max_requests=1,
        on_exceed="fallback",
        fallback_model="backup",
    ) as context:
        assert context.model == "backup"
        assert context.fell_back

    clock = Clock(4)
    rolling_client = fakeredis.FakeAsyncRedis(decode_responses=True)
    rolling_store = RedisStore(
        async_client=rolling_client,
        key_prefix="async-rolling",
        clock=clock,
    )
    rolling_policy = Policy(max_tokens=100, window=10, window_mode="rolling")
    reservation = await rolling_store.areserve([Scope("s", rolling_policy)], Reservation(tokens=10))
    assert reservation.reservation_id
    await rolling_store.acommit(
        reservation.reservation_id,
        Usage(input_tokens=10),
    )
    clock.value = 15
    assert (await rolling_store.aget_usage("s", rolling_policy)).tokens == 5
    under_limit = await rolling_store.areserve(
        [Scope("s", Policy(max_tokens=14, window=10, window_mode="rolling"))],
        Reservation(tokens=10),
    )
    assert under_limit.allowed is False
    assert under_limit.breach is not None and under_limit.breach.used == 5
    await rolling_store.areset("s")
    assert (await rolling_store.aget_usage("s", rolling_policy)).tokens == 0


@pytest.mark.asyncio
async def test_redis_async_scoped_reset_escapes_globs_and_scope_prefixes() -> None:
    client = fakeredis.FakeAsyncRedis(decode_responses=True)
    guard = QuotaGuard(store=RedisStore(async_client=client, key_prefix="async-scoped-reset"))
    for scope in ("tenant:1", "tenant:1:agent", "tenant:*", "tenant:other"):
        async with guard.limit(scope):
            pass

    await guard.areset("tenant:1")
    assert (await guard.aget_usage("tenant:1")).requests == 0
    assert (await guard.aget_usage("tenant:1:agent")).requests == 1

    await guard.areset("tenant:*")
    assert (await guard.aget_usage("tenant:*")).requests == 0
    assert (await guard.aget_usage("tenant:other")).requests == 1


def test_real_redis_when_configured() -> None:
    url = os.environ.get("LLM_QUOTA_REDIS_URL")
    if not url:
        pytest.skip("LLM_QUOTA_REDIS_URL is not set")
    import redis

    client = redis.Redis.from_url(url)
    client.ping()
    store = RedisStore(client, key_prefix="llm-quota-tests")
    guard = QuotaGuard(store=store)
    guard.reset()
    with guard.limit(scope="real", max_requests=2) as context:
        context.record_usage(input_tokens=2, output_tokens=3)
    assert guard.get_usage("real", Policy(max_requests=2)).tokens == 5

    with pytest.raises(RuntimeError), guard.limit(scope="released", estimated_tokens=10):
        raise RuntimeError
    assert guard.get_usage("released").tokens == 0

    with (
        pytest.raises(BudgetExceededError),
        guard.limit(
            scopes=[
                Scope("atomic-a", Policy(max_requests=1)),
                Scope("atomic-b", Policy(max_requests=0)),
            ]
        ),
    ):
        pass
    assert guard.get_usage("atomic-a").requests == 0

    with guard.limit(scope="warn", max_requests=1):
        pass
    with guard.limit(scope="warn", max_requests=1, on_exceed="warn") as context:
        assert context.soft_breaches
    with guard.limit(scope="fallback", max_requests=1):
        pass
    with guard.limit(
        scope="fallback",
        max_requests=1,
        on_exceed="fallback",
        fallback_model="backup",
    ) as context:
        assert context.fell_back

    rolling_clock = Clock(4)
    rolling_store = RedisStore(
        client,
        key_prefix="llm-quota-tests-rolling",
        clock=rolling_clock,
    )
    rolling = Policy(max_tokens=100, window=10, window_mode="rolling")
    seed = rolling_store.reserve([Scope("rolling", rolling)], Reservation(tokens=10))
    assert seed.reservation_id is not None
    rolling_store.commit(seed.reservation_id, Usage(input_tokens=10))
    rolling_clock.value = 15
    rolling_check = rolling_store.reserve(
        [Scope("rolling", Policy(max_tokens=14, window=10, window_mode="rolling"))],
        Reservation(tokens=10),
    )
    assert rolling_check.allowed is False
    rolling_store.reset()
    assert guard.status("real", Policy(max_requests=2)).usage.tokens == 5
    guard.reset("real")
    assert guard.get_usage("real", Policy(max_requests=2)).requests == 0
    guard.reset()

    with guard.limit(scope="limit-check", max_requests=1):
        pass
    assert guard.get_usage("limit-check", Policy(max_requests=1)).requests == 1
    guard.reset()
