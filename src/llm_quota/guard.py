from __future__ import annotations

import functools
import inspect
import time
from collections.abc import (
    AsyncIterable,
    AsyncIterator,
    Callable,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from contextvars import ContextVar
from types import TracebackType
from typing import Any, Literal, TypeVar, cast

from llm_quota.estimation import estimate_tokens
from llm_quota.exceptions import BudgetExceededError, Dimension
from llm_quota.extractors import UsageExtractor, extract_usage, merge_usage_max
from llm_quota.pricing import PricingRegistry
from llm_quota.stores.base import QuotaStore
from llm_quota.stores.memory import InMemoryStore
from llm_quota.types import (
    Breach,
    ExceedAction,
    Policy,
    QuotaStatus,
    Reservation,
    ReserveResult,
    Scope,
    Usage,
    UsageEvent,
    UsageSnapshot,
    WarningEvent,
    WindowMode,
    WindowSpec,
)

F = TypeVar("F", bound=Callable[..., Any])
WarningHook = Callable[[WarningEvent], None]
ScopeResolver = Callable[..., str]
ScopesResolver = Callable[..., Sequence[Scope]]


def _estimate_with_counter(
    prompt: str | Sequence[Mapping[str, Any]],
    token_counter: Callable[[str], int] | None,
) -> int:
    if token_counter is None:
        return estimate_tokens(prompt)
    if isinstance(prompt, str):
        return token_counter(prompt)
    total = 0
    for message in prompt:
        content = message.get("content", "")
        if isinstance(content, str):
            total += token_counter(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, Mapping) and isinstance(part.get("text"), str):
                    total += token_counter(part["text"])
        total += 4
    return total


def _resolve_scope_specs(
    *,
    scope: str | None = None,
    scopes: Sequence[Scope] | None = None,
    policy: Policy | None = None,
    max_cost_usd: float | None = None,
    max_tokens: int | None = None,
    max_input_tokens: int | None = None,
    max_output_tokens: int | None = None,
    max_requests: int | None = None,
    max_latency_ms: float | None = None,
    window: WindowSpec = "1d",
    window_mode: WindowMode = "fixed",
    on_exceed: ExceedAction = "raise",
    fallback_model: str | None = None,
    warn_threshold: float | None = None,
) -> tuple[Scope, ...]:
    if scopes is not None:
        if not scopes:
            raise ValueError("scopes must contain at least one Scope")
        return tuple(scopes)
    if scope is None:
        raise ValueError("Provide either 'scope' or 'scopes'")
    resolved_policy = policy or Policy(
        max_cost_usd=max_cost_usd,
        max_tokens=max_tokens,
        max_input_tokens=max_input_tokens,
        max_output_tokens=max_output_tokens,
        max_requests=max_requests,
        max_latency_ms=max_latency_ms,
        window=window,
        window_mode=window_mode,
        on_exceed=on_exceed,
        fallback_model=fallback_model,
        warn_threshold=warn_threshold,
    )
    return (Scope(key=scope, policy=resolved_policy),)


def _emit_threshold_warnings(
    scopes: Sequence[Scope],
    snapshots: dict[str, UsageSnapshot],
    on_warning: WarningHook | None,
) -> None:
    if on_warning is None:
        return
    for sc in scopes:
        threshold = sc.policy.warn_threshold
        if threshold is None:
            continue
        snap = snapshots.get(sc.key)
        if snap is None:
            continue
        checks: tuple[tuple[Dimension, float | None, float], ...] = (
            ("cost_usd", sc.policy.max_cost_usd, snap.cost_usd),
            ("tokens", sc.policy.max_tokens, float(snap.tokens)),
            ("input_tokens", sc.policy.max_input_tokens, float(snap.input_tokens)),
            ("output_tokens", sc.policy.max_output_tokens, float(snap.output_tokens)),
            ("requests", sc.policy.max_requests, float(snap.requests)),
        )
        for dimension, limit, used in checks:
            if limit is None or limit <= 0:
                continue
            ratio = used / limit
            if ratio >= threshold:
                on_warning(
                    WarningEvent(
                        scope=sc.key,
                        dimension=dimension,
                        limit=float(limit),
                        used=used,
                        ratio=ratio,
                        is_exceeded=used > limit + 1e-12,
                        retry_after=snap.window_reset_in,
                    )
                )


class LimitContext:
    """Active quota context yielded by `with guard.limit(...)` or `async with guard.limit(...)`."""

    def __init__(
        self,
        *,
        guard: QuotaGuard,
        scopes: tuple[Scope, ...],
        reservation: Reservation,
        model: str | None = None,
        release_on_error: bool = True,
    ) -> None:
        self._guard = guard
        self.scopes = scopes
        self._reservation = reservation
        self.requested_model = model
        self.model: str | None = model
        self.fell_back: bool = False
        self.soft_breaches: tuple[Breach, ...] = ()
        self.snapshots: dict[str, UsageSnapshot] = {}
        self.usage: Usage | None = None
        self.elapsed_ms: float = 0.0

        self._release_on_error = release_on_error
        self._reservation_id: str | None = None
        self._start_perf: float = 0.0
        self._recorded_parts: list[Usage] = []
        self._streams: list[Any] = []
        self._closed: bool = False
        self._commit_on_error: bool = False

    def _apply_reserve_result(self, result: ReserveResult) -> None:
        if result.snapshots:
            self.snapshots = result.snapshots

        if not result.allowed:
            assert result.breach is not None
            b = result.breach
            raise BudgetExceededError(
                scope=b.scope,
                dimension=b.dimension,
                limit=b.limit,
                used=b.used,
                requested=b.requested,
                retry_after=b.retry_after,
            )

        self._reservation_id = result.reservation_id
        self._start_perf = time.perf_counter()

        breaches: list[Breach] = []
        for sc, breach in result.soft_breaches:
            breaches.append(breach)
            if sc.policy.on_exceed == "fallback" and sc.policy.fallback_model:
                self.model = sc.policy.fallback_model
                self.fell_back = True
            elif sc.policy.on_exceed == "warn" and self._guard.on_warning is not None:
                ratio = (breach.used + breach.requested) / breach.limit if breach.limit > 0 else 1.0
                self._guard.on_warning(
                    WarningEvent(
                        scope=breach.scope,
                        dimension=breach.dimension,
                        limit=breach.limit,
                        used=breach.used,
                        ratio=ratio,
                        is_exceeded=True,
                        retry_after=breach.retry_after,
                    )
                )
        self.soft_breaches = tuple(breaches)

    def record(self, response: Any, *, model: str | None = None) -> Usage | None:
        """Extract and record usage from an LLM SDK response, dict, or Usage instance."""
        effective_model = model or self.model
        extracted = extract_usage(
            response,
            model=effective_model,
            custom_extractors=self._guard.extractors,
        )
        if extracted is None:
            return None
        resolved = self._resolve_cost(extracted)
        self._recorded_parts.append(resolved)
        self.usage = self._aggregate_usage()
        return resolved

    def record_usage(
        self,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        total_tokens: int | None = None,
        cached_input_tokens: int = 0,
        cost_usd: float | None = None,
        model: str | None = None,
        requests: int = 1,
    ) -> Usage:
        """Manually record token and/or cost usage."""
        raw = Usage(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
            cached_input_tokens=cached_input_tokens,
            cost_usd=cost_usd,
            model=model or self.model,
            requests=requests,
        )
        resolved = self._resolve_cost(raw)
        self._recorded_parts.append(resolved)
        self.usage = self._aggregate_usage()
        return resolved

    def wrap_stream(
        self,
        stream: Iterable[Any],
        *,
        on_missing_usage: Literal["reservation", "chunks"] = "reservation",
    ) -> Iterator[Any]:
        """Yield a stream unchanged and reconcile the best usage observed."""

        def wrapped() -> Iterator[Any]:
            merged: Usage | None = None
            model: str | None = self.model
            yielded = 0
            try:
                for chunk in stream:
                    extracted = extract_usage(
                        chunk,
                        custom_extractors=self._guard.extractors,
                    )
                    message = (
                        chunk.get("message")
                        if isinstance(chunk, dict)
                        else getattr(chunk, "message", None)
                    )
                    if extracted is None and message is not None:
                        extracted = extract_usage(
                            message,
                            custom_extractors=self._guard.extractors,
                        )
                    if extracted is not None:
                        merged = merge_usage_max(merged, extracted)
                        if extracted.model:
                            model = extracted.model
                    yielded += 1
                    yield chunk
            finally:
                if merged is not None:
                    self.record(merged, model=model)
                elif on_missing_usage == "chunks":
                    self.record_usage(
                        input_tokens=self._reservation.input_tokens,
                        output_tokens=yielded,
                        total_tokens=self._reservation.input_tokens + yielded,
                        model=model,
                    )
                else:
                    self._commit_on_error = True

        generator = wrapped()
        self._streams.append(generator)
        return generator

    def wrap_astream(
        self,
        stream: AsyncIterable[Any],
        *,
        on_missing_usage: Literal["reservation", "chunks"] = "reservation",
    ) -> AsyncIterator[Any]:
        """Asynchronously yield a stream unchanged and reconcile observed usage."""

        async def wrapped() -> AsyncIterator[Any]:
            merged: Usage | None = None
            model: str | None = self.model
            yielded = 0
            try:
                async for chunk in stream:
                    extracted = extract_usage(
                        chunk,
                        custom_extractors=self._guard.extractors,
                    )
                    message = (
                        chunk.get("message")
                        if isinstance(chunk, dict)
                        else getattr(chunk, "message", None)
                    )
                    if extracted is None and message is not None:
                        extracted = extract_usage(
                            message,
                            custom_extractors=self._guard.extractors,
                        )
                    if extracted is not None:
                        merged = merge_usage_max(merged, extracted)
                        if extracted.model:
                            model = extracted.model
                    yielded += 1
                    yield chunk
            finally:
                if merged is not None:
                    self.record(merged, model=model)
                elif on_missing_usage == "chunks":
                    self.record_usage(
                        input_tokens=self._reservation.input_tokens,
                        output_tokens=yielded,
                        total_tokens=self._reservation.input_tokens + yielded,
                        model=model,
                    )
                else:
                    self._commit_on_error = True

        generator = wrapped()
        self._streams.append(generator)
        return generator

    def _resolve_cost(self, usage: Usage) -> Usage:
        if usage.cost_usd is not None or not usage.model:
            return usage
        computed = self._guard.pricing.calculate_cost(
            model=usage.model,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cached_input_tokens=usage.cached_input_tokens,
        )
        if computed is None:
            return usage
        return Usage(
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            total_tokens=usage.total_tokens,
            cached_input_tokens=usage.cached_input_tokens,
            cost_usd=computed,
            model=usage.model,
            requests=usage.requests,
            latency_ms=usage.latency_ms,
        )

    def _aggregate_usage(self) -> Usage:
        if not self._recorded_parts:
            return Usage(
                input_tokens=self._reservation.input_tokens,
                output_tokens=self._reservation.output_tokens,
                total_tokens=self._reservation.tokens,
                cost_usd=self._reservation.cost_usd,
                model=self.model,
                requests=self._reservation.requests,
                latency_ms=self.elapsed_ms,
            )
        in_tok = sum(u.input_tokens for u in self._recorded_parts)
        out_tok = sum(u.output_tokens for u in self._recorded_parts)
        tot_tok = sum(u.effective_total_tokens for u in self._recorded_parts)
        cached_tok = sum(u.cached_input_tokens for u in self._recorded_parts)
        priced_parts = [u.cost_usd for u in self._recorded_parts if u.cost_usd is not None]
        cost = sum(priced_parts) if priced_parts else self._reservation.cost_usd
        reqs = max(1, sum(u.requests for u in self._recorded_parts))
        return Usage(
            input_tokens=in_tok,
            output_tokens=out_tok,
            total_tokens=tot_tok,
            cached_input_tokens=cached_tok,
            cost_usd=cost,
            model=self._recorded_parts[-1].model or self.model,
            requests=reqs,
            latency_ms=self.elapsed_ms,
        )

    def _check_latency_after_commit(self) -> None:
        """Emit observational latency warnings without rejecting completed calls."""
        for sc in self.scopes:
            max_lat = sc.policy.max_latency_ms
            if max_lat is None or self.elapsed_ms <= max_lat:
                continue
            if self._guard.on_warning is not None:
                self._guard.on_warning(
                    WarningEvent(
                        scope=sc.key,
                        dimension="latency_ms",
                        limit=max_lat,
                        used=self.elapsed_ms,
                        ratio=self.elapsed_ms / max_lat if max_lat > 0 else 1.0,
                        is_exceeded=True,
                        retry_after=None,
                    )
                )

    def _emit_usage_event(self) -> None:
        if self._guard.on_usage is None or self.usage is None:
            return
        self._guard.on_usage(
            UsageEvent(
                scopes=tuple(scope.key for scope in self.scopes),
                usage=self.usage,
                snapshots=self.snapshots,
                model=self.usage.model or self.model,
                fell_back=self.fell_back,
                elapsed_ms=self.elapsed_ms,
            )
        )

    def __enter__(self) -> LimitContext:
        """Reserve capacity and return the active synchronous quota context."""
        result = self._guard.store.reserve(self.scopes, self._reservation)
        self._apply_reserve_result(result)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        """Close streams, then commit usage or release an unused reservation."""
        if self._closed or self._reservation_id is None:
            return
        self._closed = True
        self.elapsed_ms = (time.perf_counter() - self._start_perf) * 1000.0
        for stream in reversed(self._streams):
            try:
                close = getattr(stream, "close", None)
                if callable(close):
                    close()
            except (RuntimeError, ValueError):
                pass
        self._streams.clear()

        if (
            exc_type is not None
            and self._release_on_error
            and not self._recorded_parts
            and not self._commit_on_error
        ):
            self._guard.store.release(self._reservation_id)
            return

        final_usage = self._aggregate_usage()
        self.usage = final_usage
        self.snapshots = self._guard.store.commit(self._reservation_id, final_usage)
        _emit_threshold_warnings(self.scopes, self.snapshots, self._guard.on_warning)
        self._emit_usage_event()
        if exc_type is None:
            self._check_latency_after_commit()

    async def __aenter__(self) -> LimitContext:
        """Reserve capacity asynchronously and return the active quota context."""
        result = await self._guard.store.areserve(self.scopes, self._reservation)
        self._apply_reserve_result(result)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        """Close streams, then asynchronously commit or release the reservation."""
        if self._closed or self._reservation_id is None:
            return
        self._closed = True
        self.elapsed_ms = (time.perf_counter() - self._start_perf) * 1000.0
        for stream in reversed(self._streams):
            try:
                aclose = getattr(stream, "aclose", None)
                if callable(aclose):
                    await aclose()
                else:
                    close = getattr(stream, "close", None)
                    if callable(close):
                        close()
            except (RuntimeError, ValueError):
                pass
        self._streams.clear()

        if (
            exc_type is not None
            and self._release_on_error
            and not self._recorded_parts
            and not self._commit_on_error
        ):
            await self._guard.store.arelease(self._reservation_id)
            return

        final_usage = self._aggregate_usage()
        self.usage = final_usage
        self.snapshots = await self._guard.store.acommit(self._reservation_id, final_usage)
        _emit_threshold_warnings(self.scopes, self.snapshots, self._guard.on_warning)
        self._emit_usage_event()
        if exc_type is None:
            self._check_latency_after_commit()


class _LimitHandle:
    """Dual context manager (sync/async) and decorator returned by `guard.limit(...)`."""

    def __init__(
        self,
        *,
        guard: QuotaGuard,
        scope: str | ScopeResolver | None,
        scopes: Sequence[Scope] | ScopesResolver | None,
        policy: Policy | None,
        max_cost_usd: float | None,
        max_tokens: int | None,
        max_input_tokens: int | None,
        max_output_tokens: int | None,
        max_requests: int | None,
        max_latency_ms: float | None,
        window: WindowSpec,
        window_mode: WindowMode,
        on_exceed: ExceedAction,
        fallback_model: str | None,
        warn_threshold: float | None,
        model: str | None,
        estimated_cost_usd: float | None,
        estimated_tokens: int | None,
        estimated_input_tokens: int | None,
        estimated_output_tokens: int | None,
        max_completion_tokens: int | None,
        prompt: str | Sequence[Mapping[str, Any]] | None,
        requests: int,
        release_on_error: bool,
        auto_extract: bool,
    ) -> None:
        self._guard = guard
        self._scope = scope
        self._scopes = scopes
        self._policy = policy
        self._max_cost_usd = max_cost_usd
        self._max_tokens = max_tokens
        self._max_input_tokens = max_input_tokens
        self._max_output_tokens = max_output_tokens
        self._max_requests = max_requests
        self._max_latency_ms = max_latency_ms
        self._window = window
        self._window_mode = window_mode
        self._on_exceed = on_exceed
        self._fallback_model = fallback_model
        self._warn_threshold = warn_threshold
        self._model = model
        self._estimated_cost_usd = estimated_cost_usd
        self._estimated_tokens = estimated_tokens
        self._estimated_input_tokens = estimated_input_tokens
        self._estimated_output_tokens = estimated_output_tokens
        self._max_completion_tokens = max_completion_tokens
        self._prompt = prompt
        self._requests = requests
        self._release_on_error = release_on_error
        self._auto_extract = auto_extract

    def _build_context(
        self,
        *args: Any,
        prompt_override: str | Sequence[Mapping[str, Any]] | None = None,
        **kwargs: Any,
    ) -> LimitContext:
        resolved_scope = self._scope(*args, **kwargs) if callable(self._scope) else self._scope
        resolved_scopes = self._scopes(*args, **kwargs) if callable(self._scopes) else self._scopes
        scope_specs = _resolve_scope_specs(
            scope=resolved_scope,
            scopes=resolved_scopes,
            policy=self._policy,
            max_cost_usd=self._max_cost_usd,
            max_tokens=self._max_tokens,
            max_input_tokens=self._max_input_tokens,
            max_output_tokens=self._max_output_tokens,
            max_requests=self._max_requests,
            max_latency_ms=self._max_latency_ms,
            window=self._window,
            window_mode=self._window_mode,
            on_exceed=self._on_exceed,
            fallback_model=self._fallback_model,
            warn_threshold=self._warn_threshold,
        )
        prompt = self._prompt if self._prompt is not None else prompt_override
        estimated_input = self._estimated_input_tokens
        estimated_output = self._estimated_output_tokens
        if estimated_input is None and prompt is not None:
            estimated_input = _estimate_with_counter(prompt, self._guard.token_counter)
        if estimated_output is None and self._max_completion_tokens is not None:
            estimated_output = self._max_completion_tokens
        input_tokens = estimated_input if estimated_input is not None else 0
        output_tokens = estimated_output if estimated_output is not None else 0
        tokens = self._estimated_tokens
        if tokens is None:
            tokens = input_tokens + output_tokens
        cost = self._estimated_cost_usd
        if cost is None:
            cost = (
                self._guard.pricing.calculate_cost(
                    model=self._model,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                )
                if self._model
                else None
            )
        return LimitContext(
            guard=self._guard,
            scopes=scope_specs,
            reservation=Reservation(
                cost_usd=cost or 0.0,
                tokens=tokens,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                requests=self._requests,
            ),
            model=self._model,
            release_on_error=self._release_on_error,
        )

    def __enter__(self) -> LimitContext:
        ctx = self._build_context()
        entered = ctx.__enter__()
        _ACTIVE.set((*_ACTIVE.get(), (self, ctx)))
        return entered

    def _pop_context(self) -> LimitContext | None:
        contexts = _ACTIVE.get()
        for index in range(len(contexts) - 1, -1, -1):
            handle, context = contexts[index]
            if handle is self:
                _ACTIVE.set((*contexts[:index], *contexts[index + 1 :]))
                return context
        return None

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        context = self._pop_context()
        if context is not None:
            context.__exit__(exc_type, exc_val, exc_tb)

    async def __aenter__(self) -> LimitContext:
        ctx = self._build_context()
        entered = await ctx.__aenter__()
        _ACTIVE.set((*_ACTIVE.get(), (self, ctx)))
        return entered

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        context = self._pop_context()
        if context is not None:
            await context.__aexit__(exc_type, exc_val, exc_tb)

    def __call__(self, func: F) -> F:
        if inspect.iscoroutinefunction(func):

            @functools.wraps(func)
            async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                bound = inspect.signature(func).bind_partial(*args, **kwargs)
                ctx = self._build_context(
                    *args,
                    prompt_override=bound.arguments.get("prompt"),
                    **kwargs,
                )
                async with ctx:
                    result = await func(*args, **kwargs)
                    if self._auto_extract:
                        ctx.record(result)
                    return result

            return cast(F, async_wrapper)

        @functools.wraps(func)
        def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
            bound = inspect.signature(func).bind_partial(*args, **kwargs)
            ctx = self._build_context(
                *args,
                prompt_override=bound.arguments.get("prompt"),
                **kwargs,
            )
            with ctx:
                result = func(*args, **kwargs)
                if self._auto_extract:
                    ctx.record(result)
                return result

        return cast(F, sync_wrapper)


_ACTIVE: ContextVar[tuple[tuple[_LimitHandle, LimitContext], ...]] = ContextVar(
    "llm_quota_active", default=()
)


class QuotaGuard:
    """Main entry point for enforcing LLM budgets, token limits, and request quotas."""

    def __init__(
        self,
        store: QuotaStore | None = None,
        *,
        pricing: PricingRegistry | None = None,
        on_warning: WarningHook | None = None,
        on_usage: Callable[[UsageEvent], None] | None = None,
        token_counter: Callable[[str], int] | None = None,
        extractors: Sequence[UsageExtractor] = (),
    ) -> None:
        """Create a guard with optional storage, pricing, hooks, and token counting."""
        self.store: QuotaStore = store if store is not None else InMemoryStore()
        self.pricing: PricingRegistry = pricing if pricing is not None else PricingRegistry()
        self.on_warning: WarningHook | None = on_warning
        self.on_usage = on_usage
        self.token_counter = token_counter
        self.extractors: tuple[UsageExtractor, ...] = tuple(extractors)

    def limit(
        self,
        scope: str | ScopeResolver | None = None,
        *,
        scopes: Sequence[Scope] | ScopesResolver | None = None,
        policy: Policy | None = None,
        max_cost_usd: float | None = None,
        max_tokens: int | None = None,
        max_input_tokens: int | None = None,
        max_output_tokens: int | None = None,
        max_requests: int | None = None,
        max_latency_ms: float | None = None,
        window: WindowSpec = "1d",
        window_mode: WindowMode = "fixed",
        on_exceed: ExceedAction = "raise",
        fallback_model: str | None = None,
        warn_threshold: float | None = None,
        model: str | None = None,
        prompt: str | Sequence[Mapping[str, Any]] | None = None,
        estimated_cost_usd: float | None = None,
        estimated_tokens: int | None = None,
        estimated_input_tokens: int | None = None,
        estimated_output_tokens: int | None = None,
        max_completion_tokens: int | None = None,
        requests: int = 1,
        release_on_error: bool = True,
        auto_extract: bool = True,
    ) -> _LimitHandle:
        """Create a sync/async context manager or decorator enforcing quota limits.

        Args:
            scope: Scope key or resolver receiving the decorated call arguments.
            scopes: Multiple scopes, or a resolver returning them.
            policy: Policy for a single scope; individual limits may be passed instead.
            max_completion_tokens: Per-call output ceiling used for pre-flight estimation.
            max_output_tokens: Policy limit on output tokens accumulated in the window.
            prompt: Input text or messages used to estimate input tokens.
            release_on_error: Release errors with no recorded usage when True.
            auto_extract: Extract usage from decorated function results when True.
        """
        return _LimitHandle(
            guard=self,
            scope=scope,
            scopes=scopes,
            policy=policy,
            max_cost_usd=max_cost_usd,
            max_tokens=max_tokens,
            max_input_tokens=max_input_tokens,
            max_output_tokens=max_output_tokens,
            max_requests=max_requests,
            max_latency_ms=max_latency_ms,
            window=window,
            window_mode=window_mode,
            on_exceed=on_exceed,
            fallback_model=fallback_model,
            warn_threshold=warn_threshold,
            model=model,
            prompt=prompt,
            estimated_cost_usd=estimated_cost_usd,
            estimated_tokens=estimated_tokens,
            estimated_input_tokens=estimated_input_tokens,
            estimated_output_tokens=estimated_output_tokens,
            max_completion_tokens=max_completion_tokens,
            requests=requests,
            release_on_error=release_on_error,
            auto_extract=auto_extract,
        )

    def get_usage(self, scope: str, policy: Policy | None = None) -> UsageSnapshot:
        """Return usage in the scope's active window, using a default policy if omitted."""
        return self.store.get_usage(scope, policy or Policy())

    async def aget_usage(self, scope: str, policy: Policy | None = None) -> UsageSnapshot:
        """Asynchronously return usage in the scope's active window."""
        return await self.store.aget_usage(scope, policy or Policy())

    def status(self, scope: str, policy: Policy) -> QuotaStatus:
        """Return usage, remaining configured limits, exhaustion, and reset time."""
        usage = self.store.get_usage(scope, policy)
        remaining = self._remaining(policy, usage)
        limits = self._limits(policy)
        return QuotaStatus(
            scope=scope,
            usage=usage,
            remaining=remaining,
            exhausted=any(value <= 0 and limits[key] > 0 for key, value in remaining.items()),
            reset_in=usage.window_reset_in,
        )

    async def astatus(self, scope: str, policy: Policy) -> QuotaStatus:
        """Asynchronously return usage, remaining limits, exhaustion, and reset time."""
        usage = await self.store.aget_usage(scope, policy)
        remaining = self._remaining(policy, usage)
        limits = self._limits(policy)
        return QuotaStatus(
            scope=scope,
            usage=usage,
            remaining=remaining,
            exhausted=any(value <= 0 and limits[key] > 0 for key, value in remaining.items()),
            reset_in=usage.window_reset_in,
        )

    @staticmethod
    def _remaining(policy: Policy, usage: UsageSnapshot) -> dict[Dimension, float]:
        fields: tuple[tuple[Dimension, str, str], ...] = (
            ("cost_usd", "max_cost_usd", "cost_usd"),
            ("tokens", "max_tokens", "tokens"),
            ("input_tokens", "max_input_tokens", "input_tokens"),
            ("output_tokens", "max_output_tokens", "output_tokens"),
            ("requests", "max_requests", "requests"),
        )
        return {
            dimension: max(
                0.0, float(getattr(policy, limit_name)) - float(getattr(usage, usage_name))
            )
            for dimension, limit_name, usage_name in fields
            if getattr(policy, limit_name) is not None
        }

    @staticmethod
    def _limits(policy: Policy) -> dict[Dimension, float]:
        return {
            "cost_usd": float(policy.max_cost_usd or 0),
            "tokens": float(policy.max_tokens or 0),
            "input_tokens": float(policy.max_input_tokens or 0),
            "output_tokens": float(policy.max_output_tokens or 0),
            "requests": float(policy.max_requests or 0),
        }

    def reset(self, scope: str | None = None) -> None:
        """Clear one exact scope's usage, or all stored usage when scope is None."""
        self.store.reset(scope)

    async def areset(self, scope: str | None = None) -> None:
        """Asynchronously clear one exact scope's usage or all stored usage."""
        await self.store.areset(scope)
