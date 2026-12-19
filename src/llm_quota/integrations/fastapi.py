from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from llm_quota.exceptions import BudgetExceededError
from llm_quota.guard import LimitContext, QuotaGuard
from llm_quota.integrations._common import error_payload, path_excluded, retry_after_headers
from llm_quota.types import Policy, Scope


def _response(exc: BudgetExceededError) -> Any:
    from starlette.responses import JSONResponse

    return JSONResponse(
        status_code=429,
        content=error_payload(exc),
        headers=retry_after_headers(exc),
    )


def install_exception_handler(app: Any) -> None:
    """Register a Starlette/FastAPI exception handler returning HTTP 429."""

    async def _quota_exception_handler(_request: Any, exc: BudgetExceededError) -> Any:
        return _response(exc)

    app.add_exception_handler(BudgetExceededError, _quota_exception_handler)


class QuotaMiddleware:
    """Pure ASGI quota middleware; keeps stream accounting open through the body."""

    def __init__(
        self,
        app: Any,
        *,
        guard: QuotaGuard,
        scope_fn: Callable[[Any], str],
        policy: Policy | None = None,
        exclude_paths: Sequence[str] = (),
        **limit_kwargs: Any,
    ) -> None:
        """Configure request scope, policy, excluded paths, and limit arguments."""
        self.app = app
        self.guard = guard
        self.scope_fn = scope_fn
        self.policy = policy
        self.exclude_paths = tuple(exclude_paths)
        self.limit_kwargs = limit_kwargs

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http" or path_excluded(
            str(scope.get("path", "")), self.exclude_paths
        ):
            await self.app(scope, receive, send)
            return

        from starlette.requests import Request

        request = Request(scope, receive=receive)
        started = False
        limit_kwargs = dict(self.limit_kwargs)
        limit_kwargs["requests"] = 1

        async def tracked_send(message: dict[str, Any]) -> None:
            nonlocal started
            if message.get("type") == "http.response.start":
                started = True
            await send(message)

        try:
            async with self.guard.limit(
                scope=self.scope_fn(request),
                policy=self.policy,
                **limit_kwargs,
            ) as context:
                scope.setdefault("state", {})["llm_quota"] = context
                try:
                    await self.app(scope, receive, tracked_send)
                except BudgetExceededError as exc:
                    if started:
                        raise
                    await _response(exc)(scope, receive, tracked_send)
        except BudgetExceededError as exc:
            if started:
                raise
            await _response(exc)(scope, receive, tracked_send)


def get_quota(request: Any) -> LimitContext | None:
    """Return the request's active quota context, if installed."""
    return getattr(request.state, "llm_quota", None)


def setup(
    app: Any,
    guard: QuotaGuard,
    *,
    scope_fn: Callable[[Any], str] | None = None,
    policy: Policy | None = None,
    exclude_paths: Sequence[str] = (),
    **limit_kwargs: Any,
) -> None:
    """Install the exception handler and optional app-wide quota middleware."""
    install_exception_handler(app)
    if scope_fn is not None:
        app.add_middleware(
            QuotaMiddleware,
            guard=guard,
            scope_fn=scope_fn,
            policy=policy,
            exclude_paths=exclude_paths,
            **limit_kwargs,
        )


def quota_dependency(
    guard: QuotaGuard,
    *,
    scope_fn: Callable[[Any], str] | None = None,
    scopes_fn: Callable[[Any], Sequence[Scope]] | None = None,
    policy: Policy | None = None,
    model: str | None = None,
    estimated_cost_usd: float | None = None,
    estimated_tokens: int | None = None,
    release_on_error: bool = True,
) -> Callable[..., Any]:
    """Create a FastAPI dependency yielding a per-request LimitContext."""
    from starlette.requests import Request

    if scope_fn is None and scopes_fn is None:
        raise ValueError("Provide either 'scope_fn' or 'scopes_fn'")

    async def _dependency(request: Any) -> Any:
        common: dict[str, Any] = {
            "model": model,
            "estimated_cost_usd": estimated_cost_usd,
            "estimated_tokens": estimated_tokens,
            "release_on_error": release_on_error,
        }
        if scopes_fn is not None:
            handle = guard.limit(scopes=scopes_fn(request), **common)
        else:
            assert scope_fn is not None
            handle = guard.limit(
                scope=scope_fn(request),
                policy=policy,
                **common,
            )
        async with handle as ctx:
            yield ctx

    _dependency.__annotations__["request"] = Request
    return _dependency
