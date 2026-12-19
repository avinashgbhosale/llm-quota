from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from llm_quota.exceptions import Dimension

WindowMode = Literal["fixed", "rolling"]
ExceedAction = Literal["raise", "warn", "fallback"]
WindowSpec = str | int | float | None

_WINDOW_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(s|m|h|d|w)\s*$", re.IGNORECASE)
_UNIT_SECONDS: dict[str, float] = {
    "s": 1.0,
    "m": 60.0,
    "h": 3600.0,
    "d": 86400.0,
    "w": 604800.0,
}


def parse_window(window: WindowSpec) -> float | None:
    """Convert a window specification into seconds, or None for lifetime/session windows."""
    if window is None:
        return None
    if isinstance(window, (int, float)):
        if window <= 0:
            raise ValueError(f"Window duration must be positive, got {window!r}")
        return float(window)

    normalized = window.strip().lower()
    if normalized in {"session", "lifetime", "forever", "none"}:
        return None

    match = _WINDOW_RE.match(normalized)
    if not match:
        raise ValueError(
            f"Invalid window format {window!r}. Expected e.g. '30s', '1m', '1h', '1d', 'session'."
        )
    value = float(match.group(1))
    unit = match.group(2).lower()
    if value <= 0:
        raise ValueError(f"Window duration must be positive, got {window!r}")
    return value * _UNIT_SECONDS[unit]


@dataclass(frozen=True, slots=True)
class Policy:
    """Quota limits and behavior for a single scope."""

    max_cost_usd: float | None = None
    max_tokens: int | None = None
    max_input_tokens: int | None = None
    max_output_tokens: int | None = None
    max_requests: int | None = None
    max_latency_ms: float | None = None
    window: WindowSpec = "1d"
    window_mode: WindowMode = "fixed"
    on_exceed: ExceedAction = "raise"
    fallback_model: str | None = None
    warn_threshold: float | None = None

    def __post_init__(self) -> None:
        parse_window(self.window)
        if self.window_mode not in {"fixed", "rolling"}:
            raise ValueError(f"Invalid window_mode: {self.window_mode!r}")
        if self.on_exceed not in {"raise", "warn", "fallback"}:
            raise ValueError(f"Invalid on_exceed action: {self.on_exceed!r}")
        if self.on_exceed == "fallback" and not self.fallback_model:
            raise ValueError("fallback_model is required when on_exceed='fallback'")
        if self.warn_threshold is not None and not (0.0 < self.warn_threshold <= 1.0):
            raise ValueError("warn_threshold must be between 0 and 1 (exclusive of 0)")
        for field_name in (
            "max_cost_usd",
            "max_tokens",
            "max_input_tokens",
            "max_output_tokens",
            "max_requests",
            "max_latency_ms",
        ):
            val = getattr(self, field_name)
            if val is not None and val < 0:
                raise ValueError(f"{field_name} must be non-negative, got {val!r}")

    @property
    def window_seconds(self) -> float | None:
        """Return the configured window in seconds, or None for lifetime usage."""
        return parse_window(self.window)


@dataclass(frozen=True, slots=True)
class Scope:
    """Binds a scope key (e.g. 'user:u1') to a Policy."""

    key: str
    policy: Policy


@dataclass(frozen=True, slots=True)
class Usage:
    """Recorded usage from an LLM call."""

    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int | None = None
    cached_input_tokens: int = 0
    cost_usd: float | None = None
    model: str | None = None
    requests: int = 1
    latency_ms: float = 0.0

    @property
    def effective_total_tokens(self) -> int:
        """Return total_tokens when set, otherwise input plus output tokens."""
        if self.total_tokens is not None:
            return self.total_tokens
        return self.input_tokens + self.output_tokens


@dataclass(frozen=True, slots=True)
class Reservation:
    """Estimated usage reserved before an LLM call executes."""

    cost_usd: float = 0.0
    tokens: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    requests: int = 1


@dataclass(frozen=True, slots=True)
class UsageSnapshot:
    """Current accumulated usage for a scope within its active window."""

    scope: str
    cost_usd: float = 0.0
    tokens: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    requests: int = 0
    window_reset_in: float | None = None


@dataclass(frozen=True, slots=True)
class Breach:
    """Details about a quota breach."""

    scope: str
    dimension: Dimension
    limit: float
    used: float
    requested: float
    retry_after: float | None = None


@dataclass(frozen=True, slots=True)
class ReserveResult:
    """Result of an atomic multi-scope reservation attempt."""

    allowed: bool
    reservation_id: str | None = None
    breach: Breach | None = None
    soft_breaches: tuple[tuple[Scope, Breach], ...] = ()
    snapshots: dict[str, UsageSnapshot] | None = None


@dataclass(frozen=True, slots=True)
class WarningEvent:
    """Emitted to warning hooks on soft breaches or warn_threshold crossings."""

    scope: str
    dimension: Dimension
    limit: float
    used: float
    ratio: float
    is_exceeded: bool
    retry_after: float | None = None


@dataclass(frozen=True, slots=True)
class UsageEvent:
    """Committed usage and the context needed for logging or metrics."""

    scopes: tuple[str, ...]
    usage: Usage
    snapshots: dict[str, UsageSnapshot]
    model: str | None
    fell_back: bool
    elapsed_ms: float


@dataclass(frozen=True, slots=True)
class QuotaStatus:
    """Current usage, remaining configured limits, and reset information."""

    scope: str
    usage: UsageSnapshot
    remaining: dict[Dimension, float]
    exhausted: bool
    reset_in: float | None
