from __future__ import annotations

import asyncio

import pytest

from llm_quota import QuotaGuard


def test_sync_stream_usage_on_last_chunk() -> None:
    guard = QuotaGuard()
    chunks = [{"delta": "a"}, {"delta": "b"}, {"usage": {"input_tokens": 4, "output_tokens": 6}}]
    with guard.limit(scope="openai") as ctx:
        assert list(ctx.wrap_stream(chunks)) == chunks
    assert guard.get_usage("openai").input_tokens == 4
    assert guard.get_usage("openai").output_tokens == 6


def test_early_break_reservation_and_chunk_fallback() -> None:
    guard = QuotaGuard()
    with guard.limit(scope="early", estimated_input_tokens=8, estimated_tokens=8) as ctx:
        for _chunk in ctx.wrap_stream(iter([1, 2])):
            break
    assert guard.get_usage("early").tokens == 8

    with guard.limit(scope="chunks", estimated_input_tokens=5) as ctx:
        for _chunk in ctx.wrap_stream(iter(["a", "b", "c"]), on_missing_usage="chunks"):
            pass
    usage = guard.get_usage("chunks")
    assert usage.input_tokens == 5
    assert usage.output_tokens == 3
    assert usage.tokens == 8


def test_sync_iterator_closed_on_context_exit() -> None:
    guard = QuotaGuard()

    def stream():
        yield {"usage": {"input_tokens": 4, "output_tokens": 3}}
        yield {"delta": "later"}

    with guard.limit(scope="sync-close") as quota:
        iterator = quota.wrap_stream(stream())
        next(iterator)
    usage = guard.get_usage("sync-close")
    assert usage.input_tokens == 4
    assert usage.output_tokens == 3


def test_sync_stream_close_error_does_not_abort_commit() -> None:
    class FailingStream:
        def close(self) -> None:
            raise RuntimeError("already running")

    guard = QuotaGuard()
    with guard.limit(scope="sync-close-error") as quota:
        quota.record_usage(input_tokens=4, output_tokens=2)
        quota._streams.append(FailingStream())

    usage = guard.get_usage("sync-close-error")
    assert usage.input_tokens == 4
    assert usage.output_tokens == 2
    assert quota._streams == []


def test_anthropic_events_and_exception() -> None:
    guard = QuotaGuard()
    events = [
        {"type": "message_start", "message": {"usage": {"input_tokens": 10}}},
        {"type": "content_block_delta", "delta": {"text": "hello"}},
        {"type": "message_delta", "usage": {"output_tokens": 5}},
        {"type": "message_delta", "usage": {"output_tokens": 12}},
    ]
    with guard.limit(scope="anthropic") as ctx:
        list(ctx.wrap_stream(events))
    usage = guard.get_usage("anthropic")
    assert (usage.input_tokens, usage.output_tokens) == (10, 12)

    def broken_stream():
        yield {"usage": {"input_tokens": 2, "output_tokens": 1}}
        raise RuntimeError("stream failed")

    with pytest.raises(RuntimeError), guard.limit(scope="broken") as ctx:
        list(ctx.wrap_stream(broken_stream()))
    assert guard.get_usage("broken").tokens == 3

    def no_usage_broken():
        yield "partial"
        raise RuntimeError("no usage before failure")

    with pytest.raises(RuntimeError), guard.limit(scope="conservative", estimated_tokens=7) as ctx:
        list(ctx.wrap_stream(no_usage_broken()))
    assert guard.get_usage("conservative").tokens == 7


@pytest.mark.asyncio
async def test_async_stream_usage_and_missing_chunks() -> None:
    guard = QuotaGuard()

    async def stream():
        yield {"delta": "one"}
        yield {"usage": {"input_tokens": 2, "output_tokens": 4}}

    with guard.limit(scope="async-stream") as ctx:
        chunks = [item async for item in ctx.wrap_astream(stream())]
    assert len(chunks) == 2
    assert guard.get_usage("async-stream").tokens == 6

    async def no_usage():
        yield 1
        yield 2

    with guard.limit(scope="async-chunks", estimated_input_tokens=3) as ctx:
        async for _item in ctx.wrap_astream(no_usage(), on_missing_usage="chunks"):
            pass
    snapshot = guard.get_usage("async-chunks")
    assert snapshot.input_tokens == 3
    assert snapshot.output_tokens == 2


@pytest.mark.asyncio
async def test_async_stream_cancellation_commits_reservation() -> None:
    guard = QuotaGuard()

    async def cancelled():
        yield "partial"
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        async with guard.limit(scope="cancelled", estimated_tokens=9) as ctx:
            async for _item in ctx.wrap_astream(cancelled()):
                pass
    assert guard.get_usage("cancelled").tokens == 9


@pytest.mark.asyncio
async def test_async_stream_closed_on_context_exit_after_break() -> None:
    guard = QuotaGuard()

    async def stream():
        yield {"usage": {"input_tokens": 4, "output_tokens": 3}}
        yield {"delta": "later"}

    async with guard.limit(scope="async-close") as quota:
        async for _item in quota.wrap_astream(stream()):
            break
    usage = guard.get_usage("async-close")
    assert usage.input_tokens == 4
    assert usage.output_tokens == 3


@pytest.mark.asyncio
async def test_async_stream_close_error_does_not_abort_commit() -> None:
    class FailingAsyncStream:
        async def aclose(self) -> None:
            raise RuntimeError("already running")

    guard = QuotaGuard()
    async with guard.limit(scope="async-close-error") as quota:
        quota.record_usage(input_tokens=4, output_tokens=2)
        quota._streams.append(FailingAsyncStream())

    usage = guard.get_usage("async-close-error")
    assert usage.input_tokens == 4
    assert usage.output_tokens == 2
    assert quota._streams == []
