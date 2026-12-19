from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence

from llm_quota.types import Policy, Reservation, ReserveResult, Scope, Usage, UsageSnapshot


class QuotaStore(ABC):
    """Abstract storage backend for quota tracking with sync and async APIs."""

    @abstractmethod
    def reserve(self, scopes: Sequence[Scope], reservation: Reservation) -> ReserveResult:
        """Atomically check and reserve capacity across all scopes."""

    @abstractmethod
    def commit(self, reservation_id: str, usage: Usage) -> dict[str, UsageSnapshot]:
        """Reconcile a reservation with actual usage and return updated snapshots."""

    @abstractmethod
    def release(self, reservation_id: str) -> None:
        """Release an uncommitted reservation (e.g. when a call fails before usage)."""

    @abstractmethod
    def get_usage(self, scope: str, policy: Policy) -> UsageSnapshot:
        """Return current usage for a scope within its active window."""

    @abstractmethod
    def reset(self, scope: str | None = None) -> None:
        """Reset stored usage for a specific scope, or all scopes if None."""

    async def areserve(self, scopes: Sequence[Scope], reservation: Reservation) -> ReserveResult:
        """Asynchronously reserve capacity using the synchronous implementation by default."""
        return self.reserve(scopes, reservation)

    async def acommit(self, reservation_id: str, usage: Usage) -> dict[str, UsageSnapshot]:
        """Asynchronously commit usage using the synchronous implementation by default."""
        return self.commit(reservation_id, usage)

    async def arelease(self, reservation_id: str) -> None:
        """Asynchronously release a reservation using the synchronous implementation by default."""
        self.release(reservation_id)

    async def aget_usage(self, scope: str, policy: Policy) -> UsageSnapshot:
        """Asynchronously read usage using the synchronous implementation by default."""
        return self.get_usage(scope, policy)

    async def areset(self, scope: str | None = None) -> None:
        """Asynchronously reset usage using the synchronous implementation by default."""
        self.reset(scope)
