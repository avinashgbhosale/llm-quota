from __future__ import annotations

import functools
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from llm_quota.exceptions import BudgetExceededError
from llm_quota.guard import QuotaGuard
from llm_quota.integrations._common import error_payload, path_excluded, retry_after_headers
from llm_quota.types import Policy


@functools.cache
def _import_path(path: str) -> Any:
    from django.utils.module_loading import import_string

    return import_string(path)


def _resolve(value: Any) -> Any:
    return _import_path(value) if isinstance(value, str) else value


def _settings() -> Mapping[str, Any]:
    from django.conf import settings

    return getattr(settings, "LLM_QUOTA", {})


def _configured() -> tuple[
    QuotaGuard, Callable[[Any], str] | None, Policy | None, Sequence[str], dict[str, Any]
]:
    config = _settings()
    guard = _resolve(config.get("GUARD"))
    scope_fn = _resolve(config.get("SCOPE_FN"))
    policy = _resolve(config.get("POLICY"))
    if guard is None:
        raise RuntimeError("LLM_QUOTA['GUARD'] must be configured")
    return (
        guard,
        scope_fn,
        policy,
        config.get("EXCLUDE_PATHS", ()),
        dict(config.get("LIMIT_KWARGS", {})),
    )


def budget_exceeded_response(exc: BudgetExceededError) -> Any:
    """Create the standard JSON HTTP 429 response."""
    from django.http import JsonResponse

    response = JsonResponse(error_payload(exc), status=429)
    for key, value in retry_after_headers(exc).items():
        response[key] = value
    return response


class QuotaMiddleware:
    """Apply request-wide synchronous quotas from Django settings."""

    sync_capable = True
    async_capable = False

    def __init__(self, get_response: Callable[[Any], Any]) -> None:
        """Resolve quota settings and wrap Django's synchronous response handler."""
        self.get_response = get_response
        self.guard, self.scope_fn, self.policy, self.exclude_paths, self.limit_kwargs = (
            _configured()
        )

    def __call__(self, request: Any) -> Any:
        if self.scope_fn is None or path_excluded(request.path, self.exclude_paths):
            return self.get_response(request)
        kwargs = dict(self.limit_kwargs)
        kwargs["requests"] = 1
        try:
            with self.guard.limit(
                scope=self.scope_fn(request),
                policy=self.policy,
                **kwargs,
            ) as context:
                request.llm_quota = context
                return self.get_response(request)
        except BudgetExceededError as exc:
            return budget_exceeded_response(exc)

    def process_exception(self, request: Any, exception: BaseException) -> Any:
        """Convert quota breaches raised by a view into HTTP 429 responses."""
        if isinstance(exception, BudgetExceededError):
            return budget_exceeded_response(exception)
        return None


def quota_limit(
    scope_fn: Callable[[Any], str] | str | None = None,
    *,
    guard: QuotaGuard | str | None = None,
    **limit_kwargs: Any,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Decorate a Django view with quota settings and optional route overrides."""

    def decorate(view: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(view)
        def wrapped(request: Any, *args: Any, **kwargs: Any) -> Any:
            configured_guard, configured_scope, configured_policy, _, defaults = _configured()
            active_guard = _resolve(guard) if guard is not None else configured_guard
            active_scope = _resolve(scope_fn) if scope_fn is not None else configured_scope
            if active_scope is None:
                raise RuntimeError("LLM_QUOTA['SCOPE_FN'] or quota_limit(scope_fn=...) is required")
            active_policy = _resolve(
                limit_kwargs.get("policy", defaults.pop("policy", configured_policy))
            )
            active_kwargs = {**defaults, **limit_kwargs}
            active_kwargs.pop("policy", None)
            active_kwargs["requests"] = 1
            try:
                with active_guard.limit(
                    scope=active_scope(request),
                    policy=active_policy,
                    **active_kwargs,
                ) as context:
                    request.llm_quota = context
                    return view(request, *args, **kwargs)
            except BudgetExceededError as exc:
                return budget_exceeded_response(exc)

        return wrapped

    return decorate
