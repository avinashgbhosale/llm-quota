from __future__ import annotations

import asyncio
import contextvars
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Thread

import pytest

from llm_quota import BudgetExceededError, QuotaGuard, Usage

_module_guard = QuotaGuard()
_module_handle = _module_guard.limit(scope="module-handle", max_requests=100)


def test_atomic_thread_reservations_with_shared_handle() -> None:
    guard = QuotaGuard()
    handle = guard.limit(
        scope="threads",
        max_cost_usd=1.0,
        estimated_cost_usd=0.1,
    )
    barrier = Barrier(50)

    def request(_: int) -> bool:
        barrier.wait()
        try:
            with handle as ctx:
                ctx.record_usage(cost_usd=0.1)
            return True
        except BudgetExceededError:
            return False

    with ThreadPoolExecutor(max_workers=50) as executor:
        outcomes = list(executor.map(request, range(50)))
    assert sum(outcomes) == 10
    assert guard.get_usage("threads").cost_usd <= 1.0 + 1e-9


def test_fresh_handles_do_not_accumulate_contextvars() -> None:
    guard = QuotaGuard()
    measurements: list[tuple[int, int]] = []

    def run_sequential_requests() -> None:
        baseline = len(contextvars.copy_context())
        for _ in range(1000):
            with guard.limit("u"):
                pass
        measurements.append((baseline, len(contextvars.copy_context())))

    worker = Thread(target=run_sequential_requests)
    worker.start()
    worker.join()

    baseline, after = measurements[0]
    assert after <= baseline + 1


@pytest.mark.asyncio
async def test_atomic_async_reservations_and_contextvar_isolation() -> None:
    guard = QuotaGuard()
    shared = guard.limit(scope="tasks", max_cost_usd=1.0, estimated_cost_usd=0.1)

    async def request(index: int) -> bool:
        try:
            async with shared as ctx:
                await asyncio.sleep(0)
                ctx.record(Usage(cost_usd=0.1, model=f"model-{index}"))
            return True
        except BudgetExceededError:
            return False

    successes = await asyncio.gather(*(request(index) for index in range(50)))
    assert sum(successes) == 10
    assert guard.get_usage("tasks").cost_usd <= 1.0 + 1e-9

    nested_handle = guard.limit(scope="nested", max_requests=30)

    async def nested(index: int) -> None:
        async with nested_handle as outer:
            outer.record_usage(input_tokens=index + 1)
            async with nested_handle as inner:
                inner.record_usage(output_tokens=index + 2)

    await asyncio.gather(*(nested(index) for index in range(10)))
    snapshot = guard.get_usage("nested")
    assert snapshot.input_tokens == sum(range(1, 11))
    assert snapshot.output_tokens == sum(range(2, 12))


@pytest.mark.asyncio
async def test_module_level_handle_is_isolated_between_tasks() -> None:
    async def use_handle(index: int) -> None:
        async with _module_handle as context:
            await asyncio.sleep(0)
            context.record_usage(input_tokens=index + 1, output_tokens=index + 2)

    await asyncio.gather(*(use_handle(index) for index in range(20)))
    usage = _module_guard.get_usage("module-handle")
    assert usage.input_tokens == sum(range(1, 21))
    assert usage.output_tokens == sum(range(2, 22))
