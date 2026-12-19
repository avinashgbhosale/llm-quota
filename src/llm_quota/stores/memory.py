from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

from llm_quota.exceptions import Dimension
from llm_quota.stores.base import QuotaStore
from llm_quota.types import (
    Breach,
    Policy,
    Reservation,
    ReserveResult,
    Scope,
    Usage,
    UsageSnapshot,
)

BucketKey = tuple[str, Literal["lifetime", "rolling", "fixed"], float | None, int | None]


@dataclass(slots=True)
class _Entry:
    timestamp: float
    cost_usd: float
    tokens: int
    input_tokens: int
    output_tokens: int
    requests: int
    reservation_id: str | None = None


@dataclass(slots=True)
class _ActiveReservation:
    scopes: tuple[Scope, ...]
    bucket_keys: tuple[BucketKey, ...]


def _check_policy_breach(
    scope: Scope,
    snapshot: UsageSnapshot,
    reservation: Reservation,
) -> Breach | None:
    policy = scope.policy
    checks: tuple[tuple[Dimension, float | None, float, float], ...] = (
        ("cost_usd", policy.max_cost_usd, snapshot.cost_usd, reservation.cost_usd),
        ("tokens", policy.max_tokens, float(snapshot.tokens), float(reservation.tokens)),
        (
            "input_tokens",
            policy.max_input_tokens,
            float(snapshot.input_tokens),
            float(reservation.input_tokens),
        ),
        (
            "output_tokens",
            policy.max_output_tokens,
            float(snapshot.output_tokens),
            float(reservation.output_tokens),
        ),
        (
            "requests",
            policy.max_requests,
            float(snapshot.requests),
            float(reservation.requests),
        ),
    )
    for dimension, limit, used, requested in checks:
        if limit is None:
            continue
        # Block if already over limit, or if adding requested would exceed limit.
        if used + requested > limit + 1e-12 or (requested == 0 and used >= limit > 0):
            return Breach(
                scope=scope.key,
                dimension=dimension,
                limit=float(limit),
                used=used,
                requested=requested,
                retry_after=snapshot.window_reset_in,
            )
    return None


class InMemoryStore(QuotaStore):
    """Thread-safe store with fixed windows and exact rolling-window accounting."""

    def __init__(self, *, clock: Callable[[], float] = time.time) -> None:
        """Initialize the store with an optional clock for deterministic windows."""
        self._clock = clock
        self._lock = threading.RLock()
        self._buckets: dict[BucketKey, list[_Entry]] = {}
        self._reservations: dict[str, _ActiveReservation] = {}

    def _bucket_key(self, scope: str, policy: Policy, now: float) -> tuple[BucketKey, float | None]:
        window_seconds = policy.window_seconds
        if window_seconds is None:
            return (scope, "lifetime", None, None), None
        if policy.window_mode == "rolling":
            return (scope, "rolling", window_seconds, None), window_seconds
        bucket_id = int(now // window_seconds)
        return (scope, "fixed", window_seconds, bucket_id), window_seconds

    def _prune_fixed_buckets(self, scope: str, window_seconds: float, bucket_id: int) -> None:
        active_keys = {key for active in self._reservations.values() for key in active.bucket_keys}
        for key in tuple(self._buckets):
            if (
                key[0] == scope
                and key[1] == "fixed"
                and key[2] == window_seconds
                and key[3] is not None
                and key[3] < bucket_id
                and key not in active_keys
            ):
                self._buckets.pop(key, None)

    def _compact_bucket(self, key: BucketKey) -> None:
        if key[1] == "rolling":
            return
        entries = self._buckets.get(key, [])
        committed = [entry for entry in entries if entry.reservation_id is None]
        if len(committed) <= 1:
            return
        pending = [entry for entry in entries if entry.reservation_id is not None]
        self._buckets[key] = [
            _Entry(
                timestamp=min(entry.timestamp for entry in committed),
                cost_usd=sum(entry.cost_usd for entry in committed),
                tokens=sum(entry.tokens for entry in committed),
                input_tokens=sum(entry.input_tokens for entry in committed),
                output_tokens=sum(entry.output_tokens for entry in committed),
                requests=sum(entry.requests for entry in committed),
            ),
            *pending,
        ]

    def _prune_and_snapshot(
        self,
        scope: str,
        policy: Policy,
        now: float,
    ) -> tuple[BucketKey, UsageSnapshot]:
        bucket_key, window_seconds = self._bucket_key(scope, policy, now)
        entries = self._buckets.get(bucket_key)

        if entries is not None and policy.window_mode == "rolling" and window_seconds is not None:
            cutoff = now - window_seconds
            entries = [e for e in entries if e.timestamp > cutoff]
            if entries:
                self._buckets[bucket_key] = entries
            else:
                self._buckets.pop(bucket_key, None)
                entries = None

        cost_usd = 0.0
        tokens = 0
        input_tokens = 0
        output_tokens = 0
        requests = 0
        oldest_ts: float | None = None

        if entries:
            for entry in entries:
                cost_usd += entry.cost_usd
                tokens += entry.tokens
                input_tokens += entry.input_tokens
                output_tokens += entry.output_tokens
                requests += entry.requests
                if oldest_ts is None or entry.timestamp < oldest_ts:
                    oldest_ts = entry.timestamp

        reset_in: float | None = None
        if window_seconds is not None:
            if policy.window_mode == "rolling":
                reset_in = (
                    max(0.0, (oldest_ts + window_seconds) - now)
                    if oldest_ts is not None
                    else window_seconds
                )
            else:
                bucket_id = int(now // window_seconds)
                reset_in = max(0.0, ((bucket_id + 1) * window_seconds) - now)

        return bucket_key, UsageSnapshot(
            scope=scope,
            cost_usd=cost_usd,
            tokens=tokens,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            requests=requests,
            window_reset_in=reset_in,
        )

    def reserve(self, scopes: Sequence[Scope], reservation: Reservation) -> ReserveResult:
        """Atomically check and reserve capacity across the requested scopes."""
        with self._lock:
            now = self._clock()
            bucket_keys: list[BucketKey] = []
            snapshots: dict[str, UsageSnapshot] = {}
            soft_breaches: list[tuple[Scope, Breach]] = []

            for scope in scopes:
                if scope.policy.window_mode == "fixed" and scope.policy.window_seconds is not None:
                    current_bucket_id = int(now // scope.policy.window_seconds)
                    current_bucket_key = (
                        scope.key,
                        "fixed",
                        scope.policy.window_seconds,
                        current_bucket_id,
                    )
                    if current_bucket_key not in self._buckets:
                        self._prune_fixed_buckets(
                            scope.key,
                            scope.policy.window_seconds,
                            current_bucket_id,
                        )
                bkey, snap = self._prune_and_snapshot(scope.key, scope.policy, now)
                bucket_keys.append(bkey)
                snapshots[scope.key] = snap

                breach = _check_policy_breach(scope, snap, reservation)
                if breach is not None:
                    if scope.policy.on_exceed == "raise":
                        return ReserveResult(
                            allowed=False,
                            breach=breach,
                            snapshots=snapshots,
                        )
                    soft_breaches.append((scope, breach))

            reservation_id = uuid.uuid4().hex
            entry = _Entry(
                timestamp=now,
                cost_usd=reservation.cost_usd,
                tokens=reservation.tokens,
                input_tokens=reservation.input_tokens,
                output_tokens=reservation.output_tokens,
                requests=reservation.requests,
                reservation_id=reservation_id,
            )

            post_snapshots: dict[str, UsageSnapshot] = {}
            for scope, bkey in zip(scopes, bucket_keys, strict=True):
                self._buckets.setdefault(bkey, []).append(
                    _Entry(
                        timestamp=entry.timestamp,
                        cost_usd=entry.cost_usd,
                        tokens=entry.tokens,
                        input_tokens=entry.input_tokens,
                        output_tokens=entry.output_tokens,
                        requests=entry.requests,
                        reservation_id=reservation_id,
                    )
                )
                _, post_snap = self._prune_and_snapshot(scope.key, scope.policy, now)
                post_snapshots[scope.key] = post_snap

            self._reservations[reservation_id] = _ActiveReservation(
                scopes=tuple(scopes),
                bucket_keys=tuple(bucket_keys),
            )

            return ReserveResult(
                allowed=True,
                reservation_id=reservation_id,
                soft_breaches=tuple(soft_breaches),
                snapshots=post_snapshots,
            )

    def commit(self, reservation_id: str, usage: Usage) -> dict[str, UsageSnapshot]:
        """Reconcile a pending reservation with actual usage."""
        with self._lock:
            active = self._reservations.pop(reservation_id, None)
            if active is None:
                return {}

            now = self._clock()
            cost_usd = usage.cost_usd if usage.cost_usd is not None else 0.0
            total_tokens = usage.effective_total_tokens
            snapshots: dict[str, UsageSnapshot] = {}

            for scope, bkey in zip(active.scopes, active.bucket_keys, strict=True):
                entries = self._buckets.get(bkey, [])
                replaced = False
                for entry in entries:
                    if entry.reservation_id == reservation_id:
                        entry.cost_usd = cost_usd
                        entry.tokens = total_tokens
                        entry.input_tokens = usage.input_tokens
                        entry.output_tokens = usage.output_tokens
                        entry.requests = usage.requests
                        entry.reservation_id = None
                        replaced = True
                        break
                if not replaced:
                    self._buckets.setdefault(bkey, []).append(
                        _Entry(
                            timestamp=now,
                            cost_usd=cost_usd,
                            tokens=total_tokens,
                            input_tokens=usage.input_tokens,
                            output_tokens=usage.output_tokens,
                            requests=usage.requests,
                            reservation_id=None,
                        )
                    )
                self._compact_bucket(bkey)
                _, snap = self._prune_and_snapshot(scope.key, scope.policy, now)
                snapshots[scope.key] = snap

            return snapshots

    def release(self, reservation_id: str) -> None:
        """Release a pending reservation without recording usage."""
        with self._lock:
            active = self._reservations.pop(reservation_id, None)
            if active is None:
                return
            for bkey in active.bucket_keys:
                entries = self._buckets.get(bkey)
                if not entries:
                    continue
                remaining = [e for e in entries if e.reservation_id != reservation_id]
                if remaining:
                    self._buckets[bkey] = remaining
                else:
                    self._buckets.pop(bkey, None)

    def get_usage(self, scope: str, policy: Policy) -> UsageSnapshot:
        """Return current usage for a scope under the supplied policy window."""
        with self._lock:
            now = self._clock()
            _, snap = self._prune_and_snapshot(scope, policy, now)
            return snap

    def reset(self, scope: str | None = None) -> None:
        """Clear one exact scope, or all scopes when scope is None."""
        with self._lock:
            if scope is None:
                self._buckets.clear()
                self._reservations.clear()
                return
            for key in [key for key in self._buckets if key[0] == scope]:
                self._buckets.pop(key, None)
