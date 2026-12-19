from __future__ import annotations

import functools
from collections.abc import Callable, Sequence
from typing import Any

from llm_quota.exceptions import BudgetExceededError
from llm_quota.guard import LimitContext, QuotaGuard
from llm_quota.integrations._common import error_payload, path_excluded, retry_after_headers
from llm_quota.types import Policy


class FlaskQuota:
    """Register Flask request-wide quota handling and per-route decorators."""

    def __init__(
        self,
        guard: QuotaGuard,
        app: Any = None,
        *,
        scope_fn: Callable[[Any], str] | None = None,
        policy: Policy | None = None,
        exclude_paths: Sequence[str] = (),
        **limit_kwargs: Any,
    ) -> None:
        """Configure Flask quota hooks and optionally initialize an app."""
        self.guard = guard
        self.scope_fn = scope_fn
        self.policy = policy
        self.exclude_paths = tuple(exclude_paths)
        self.limit_kwargs = limit_kwargs
        if app is not None:
            self.init_app(app)

    def init_app(self, app: Any) -> None:
        """Register error handling and optional request-wide quota hooks."""
        from flask import g, jsonify, request

        app.extensions["llm_quota"] = self

        def handle_budget_exceeded(exc: BudgetExceededError) -> Any:
            return jsonify(error_payload(exc)), 429, retry_after_headers(exc)

        app.register_error_handler(BudgetExceededError, handle_budget_exceeded)

        scope_fn = self.scope_fn
        if scope_fn is not None:

            def open_quota_context() -> None:
                if path_excluded(request.path, self.exclude_paths):
                    return
                kwargs = dict(self.limit_kwargs)
                kwargs["requests"] = 1
                handle = self.guard.limit(
                    scope=scope_fn(request),
                    policy=self.policy,
                    **kwargs,
                )
                context = handle.__enter__()
                g._llm_quota_handle = handle
                g.llm_quota = context

            app.before_request(open_quota_context)

            def close_quota_context(exc: BaseException | None) -> None:
                handle = getattr(g, "_llm_quota_handle", None)
                if handle is not None:
                    handle.__exit__(
                        type(exc) if exc is not None else None,
                        exc,
                        exc.__traceback__ if exc is not None else None,
                    )

            app.teardown_request(close_quota_context)

    def limit(
        self,
        scope_fn: Callable[[Any], str] | None = None,
        **limit_kwargs: Any,
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        """Decorate a view with a quota context, overriding app defaults as needed."""
        resolved_scope_fn = scope_fn or self.scope_fn
        if resolved_scope_fn is None:
            raise ValueError("Provide scope_fn to FlaskQuota or FlaskQuota.limit")
        merged_kwargs = {**self.limit_kwargs, **limit_kwargs}
        policy = merged_kwargs.pop("policy", self.policy)

        def decorate(func: Callable[..., Any]) -> Callable[..., Any]:
            @functools.wraps(func)
            def wrapped(*args: Any, **kwargs: Any) -> Any:
                from flask import g, request

                call_kwargs = dict(merged_kwargs)
                call_kwargs["requests"] = 1
                with self.guard.limit(
                    scope=resolved_scope_fn(request),
                    policy=policy,
                    **call_kwargs,
                ) as context:
                    g.llm_quota = context
                    return func(*args, **kwargs)

            return wrapped

        return decorate


def current_quota() -> LimitContext | None:
    """Return the active Flask request's quota context, if present."""
    from flask import g

    return getattr(g, "llm_quota", None)
