from __future__ import annotations

from typing import Literal

Dimension = Literal[
    "cost_usd",
    "tokens",
    "input_tokens",
    "output_tokens",
    "requests",
    "latency_ms",
]


class QuotaError(Exception):
    """Base exception for llm-quota."""


class BudgetExceededError(QuotaError):
    """Raised when a call would exceed or has exceeded a configured quota."""

    def __init__(
        self,
        *,
        scope: str,
        dimension: Dimension,
        limit: float,
        used: float,
        requested: float = 0.0,
        retry_after: float | None = None,
        message: str | None = None,
    ) -> None:
        """Create a breach error with the scope, limit, observed usage, and retry delay."""
        self.scope = scope
        self.dimension = dimension
        self.limit = limit
        self.used = used
        self.requested = requested
        self.retry_after = retry_after

        if message is None:
            retry_part = f" (retry after {retry_after:.1f}s)" if retry_after is not None else ""
            message = (
                f"Quota exceeded for scope '{scope}' on {dimension}: "
                f"used={used:g}, requested={requested:g}, limit={limit:g}{retry_part}"
            )
        super().__init__(message)
