from __future__ import annotations

import pytest

from llm_quota import (
    BudgetExceededError,
    Policy,
    QuotaGuard,
    Scope,
    Usage,
)


class Clock:
    def __init__(self, value: float = 0) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value


def test_cost_and_request_limits() -> None:
    guard = QuotaGuard()
    with (
        pytest.raises(BudgetExceededError) as caught,
        guard.limit(scope="user:1", max_cost_usd=0.1, estimated_cost_usd=0.2),
    ):
        pass
    exc = caught.value
    assert (exc.scope, exc.dimension, exc.limit, exc.used, exc.requested) == (
        "user:1",
        "cost_usd",
        0.1,
        0.0,
        0.2,
    )
    assert exc.retry_after is not None
    assert 0 < exc.retry_after <= 86400

    handle = guard.limit(scope="requests", max_requests=1)
    with handle:
        pass
    with pytest.raises(BudgetExceededError) as caught, handle:
        pass
    assert caught.value.dimension == "requests"


def test_multiscope_atomicity() -> None:
    guard = QuotaGuard()
    with guard.limit(scope="b", max_requests=1):
        pass
    with (
        pytest.raises(BudgetExceededError),
        guard.limit(
            scopes=[
                Scope("a", Policy(max_requests=2)),
                Scope("b", Policy(max_requests=1)),
            ]
        ),
    ):
        pass
    assert guard.get_usage("a", Policy(max_requests=2)).requests == 0


def test_release_on_error_and_commit_recorded_usage() -> None:
    guard = QuotaGuard()
    with pytest.raises(RuntimeError), guard.limit(scope="release", max_requests=10):
        raise RuntimeError("failed")
    assert guard.get_usage("release").requests == 0

    with pytest.raises(RuntimeError), guard.limit(scope="commit", max_requests=10) as ctx:
        ctx.record_usage(input_tokens=3, output_tokens=2)
        raise RuntimeError("failed after usage")
    assert guard.get_usage("commit").tokens == 5


def test_warn_fallback_threshold_and_latency() -> None:
    warnings = []
    guard = QuotaGuard(on_warning=warnings.append)
    with guard.limit(scope="warn", max_requests=1):
        pass
    with guard.limit(
        scope="warn",
        max_requests=1,
        on_exceed="warn",
        warn_threshold=0.5,
    ) as ctx:
        assert ctx.soft_breaches
    assert any(event.is_exceeded for event in warnings)

    with guard.limit(scope="threshold", max_requests=4, warn_threshold=0.5):
        pass
    with guard.limit(scope="threshold", max_requests=4, warn_threshold=0.5):
        pass
    assert any(event.ratio == 0.5 and not event.is_exceeded for event in warnings)

    with guard.limit(scope="fallback", max_requests=1):
        pass
    with guard.limit(
        scope="fallback",
        max_requests=1,
        on_exceed="fallback",
        fallback_model="backup",
        model="primary",
    ) as ctx:
        assert ctx.model == "backup"
        assert ctx.fell_back

    with guard.limit(scope="latency", max_latency_ms=0):
        pass
    latency_warning = next(event for event in warnings if event.scope == "latency")
    assert latency_warning.dimension == "latency_ms"
    assert latency_warning.is_exceeded
    with guard.limit(
        scope="latency-warn",
        max_latency_ms=0,
        on_exceed="warn",
    ):
        pass
    assert any(event.dimension == "latency_ms" for event in warnings)


def test_decorator_auto_extract_and_scope_resolver() -> None:
    guard = QuotaGuard()

    @guard.limit(lambda user_id: user_id, auto_extract=True)
    def invoke(user_id: str) -> dict[str, object]:
        return {"usage": {"input_tokens": 7, "output_tokens": 3}}

    invoke("person-42")
    assert guard.get_usage("person-42").tokens == 10


def test_decorator_estimates_prompt_per_call() -> None:
    guard = QuotaGuard()

    @guard.limit("prompt-decorator", max_input_tokens=2)
    def invoke(prompt: str) -> str:
        return prompt

    invoke("abcdefgh")
    assert guard.get_usage("prompt-decorator").input_tokens == 2


def test_explicit_input_estimate_counts_toward_token_limit() -> None:
    guard = QuotaGuard()
    with (
        pytest.raises(BudgetExceededError) as caught,
        guard.limit("u", max_tokens=1_000, estimated_input_tokens=5_000),
    ):
        pass
    assert caught.value.dimension == "tokens"
    assert caught.value.requested == 5_000


def test_unpriced_usage_keeps_estimated_cost() -> None:
    guard = QuotaGuard()
    with guard.limit("unpriced", estimated_cost_usd=0.10) as context:
        context.record_usage(input_tokens=3, model="unknown-model")
    assert guard.get_usage("unpriced").cost_usd == 0.10


@pytest.mark.asyncio
async def test_async_decorator_and_status() -> None:
    guard = QuotaGuard()

    @guard.limit(lambda user_id: user_id, max_requests=2)
    async def invoke(user_id: str) -> dict[str, object]:
        return {"usage": {"input_tokens": 1, "output_tokens": 2}}

    await invoke("async-person")
    status = await guard.astatus("async-person", Policy(max_requests=2))
    assert status.remaining == {"requests": 1.0}
    assert status.exhausted is False


def test_windows_estimation_and_custom_token_counter() -> None:
    from llm_quota import InMemoryStore

    clock = Clock()
    guard = QuotaGuard(store=InMemoryStore(clock=clock))
    with guard.limit(scope="fixed", max_requests=1, window=10):
        pass
    clock.value = 10
    with guard.limit(scope="fixed", max_requests=1, window=10):
        pass
    assert guard.get_usage("fixed", Policy(max_requests=1, window=10)).requests == 1

    clock.value = 0
    with guard.limit(scope="rolling", max_requests=1, window=10, window_mode="rolling"):
        pass
    clock.value = 10
    with guard.limit(scope="rolling", max_requests=1, window=10, window_mode="rolling"):
        pass
    assert (
        guard.get_usage(
            "rolling", Policy(max_requests=1, window=10, window_mode="rolling")
        ).requests
        == 1
    )

    with (
        pytest.raises(BudgetExceededError) as caught,
        guard.limit(
            scope="estimated",
            max_tokens=19,
            prompt="x" * 40,
            max_completion_tokens=10,
            model="gpt-4o",
        ),
    ):
        pass
    assert caught.value.dimension == "tokens"

    with (
        pytest.raises(BudgetExceededError) as caught,
        guard.limit(
            scope="estimated-cost",
            max_cost_usd=0.00001,
            prompt="x",
            max_completion_tokens=1,
            model="gpt-4o",
        ),
    ):
        pass
    assert caught.value.dimension == "cost_usd"
    with guard.limit(
        scope="explicit-estimates",
        max_tokens=5,
        prompt="x" * 40,
        max_completion_tokens=10,
        estimated_tokens=1,
        estimated_cost_usd=0,
        model="gpt-4o",
    ):
        pass

    custom = QuotaGuard(token_counter=lambda text: len(text))
    with (
        pytest.raises(BudgetExceededError),
        custom.limit(scope="custom", max_input_tokens=2, prompt="abc"),
    ):
        pass


def test_policy_output_limit_is_not_a_per_call_estimate() -> None:
    guard = QuotaGuard()
    policy = Policy(max_output_tokens=1_000_000)
    with guard.limit("u", max_output_tokens=1_000_000, model="gpt-4o", prompt="hi"):
        pass
    assert guard.get_usage("u", policy).output_tokens == 0

    completion_call = guard.limit(
        "completion",
        max_cost_usd=0.0001,
        model="gpt-4o",
        prompt="hi",
        max_completion_tokens=800,
    )
    context = completion_call._build_context()
    assert context._reservation.output_tokens == 800

    with pytest.raises(BudgetExceededError) as caught, completion_call:
        pass
    assert caught.value.dimension == "cost_usd"


def test_rolling_window_exact_expiry_and_count_only_hook() -> None:
    from llm_quota import InMemoryStore

    clock = Clock()
    events = []
    guard = QuotaGuard(store=InMemoryStore(clock=clock), on_usage=events.append)
    with guard.limit(scope="account", policy=Policy()) as context:
        context.record_usage(input_tokens=3, output_tokens=2, cost_usd=0.012)
    count_only = guard.get_usage("account")
    assert count_only.requests == 1
    assert count_only.tokens == 5
    assert count_only.cost_usd == 0.012
    assert len(events) == 1
    assert events[0].usage.requests == 1

    with guard.limit(scope="rolling", max_requests=1, window=10, window_mode="rolling"):
        pass
    clock.value = 10
    assert (
        guard.get_usage(
            "rolling", Policy(max_requests=1, window=10, window_mode="rolling")
        ).requests
        == 0
    )


def test_usage_hook_and_status_remaining() -> None:
    events = []
    guard = QuotaGuard(on_usage=events.append)
    policy = Policy(max_requests=2, max_tokens=5, max_latency_ms=100)
    with guard.limit(scope="hook", policy=policy) as ctx:
        ctx.record_usage(input_tokens=2, output_tokens=1)
    assert events[0].scopes == ("hook",)
    assert events[0].usage.effective_total_tokens == 3
    status = guard.status("hook", policy)
    assert status.remaining == {"tokens": 2.0, "requests": 1.0}
    assert "latency_ms" not in status.remaining
    assert not status.exhausted

    with guard.limit(scope="hook", policy=policy) as ctx:
        ctx.record(Usage(input_tokens=3))
    status = guard.status("hook", policy)
    assert status.exhausted

    event_count = len(events)
    with pytest.raises(RuntimeError), guard.limit(scope="released-hook", policy=policy):
        raise RuntimeError("release")
    assert len(events) == event_count


@pytest.mark.asyncio
async def test_async_context_and_async_status() -> None:
    events = []
    guard = QuotaGuard(on_usage=events.append)
    policy = Policy(max_requests=2)
    async with guard.limit(scope="async", policy=policy) as ctx:
        ctx.record_usage(input_tokens=1)
    status = await guard.astatus("async", policy)
    assert status.remaining["requests"] == 1
    assert len(events) == 1
