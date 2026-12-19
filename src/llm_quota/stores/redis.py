from __future__ import annotations

import json
import re
import time
import uuid
from collections.abc import Callable, Iterable, Sequence
from typing import Any, cast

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


def _escape_glob(value: str) -> str:
    return "".join(f"\\{char}" if char in "*?[]\\" else char for char in value)


def _scoped_bucket_keys(keys: Iterable[Any], literal_prefix: str) -> list[Any]:
    selected = []
    for key in keys:
        key_text = key.decode("utf-8") if isinstance(key, bytes) else str(key)
        if not key_text.startswith(literal_prefix):
            continue
        remainder = key_text[len(literal_prefix) :]
        if re.fullmatch(r"^(lifetime|[^:]+:-?\d+)$", remainder):
            selected.append(key)
    return selected


# Atomic multi-scope reserve script.
# KEYS: [current_1..current_n, previous_1..previous_n, reservation_key]
# ARGV: [payload_json]
_RESERVE_LUA = """
local payload = cjson.decode(ARGV[1])
local scopes = payload.scopes
local req = payload.reservation
local res_ttl = payload.reservation_ttl
local n = #scopes
local res_key = KEYS[(2 * n) + 1]

local dims = {"cost_usd", "tokens", "input_tokens", "output_tokens", "requests"}
local snapshots = {}
local soft_breaches = {}

for i = 1, n do
    local ukey = KEYS[i]
    local pkey = KEYS[n + i]
    local sc = scopes[i]
    local raw = redis.call(
        "HMGET", ukey, "cost_usd", "tokens", "input_tokens", "output_tokens", "requests"
    )
    local prev = redis.call(
        "HMGET", pkey, "cost_usd", "tokens", "input_tokens", "output_tokens", "requests"
    )
    local snap = {
        cost_usd = (tonumber(raw[1]) or 0) + ((tonumber(prev[1]) or 0) * sc.weight),
        tokens = (tonumber(raw[2]) or 0) + ((tonumber(prev[2]) or 0) * sc.weight),
        input_tokens = (tonumber(raw[3]) or 0) + ((tonumber(prev[3]) or 0) * sc.weight),
        output_tokens = (tonumber(raw[4]) or 0) + ((tonumber(prev[4]) or 0) * sc.weight),
        requests = (tonumber(raw[5]) or 0) + ((tonumber(prev[5]) or 0) * sc.weight),
    }
    snapshots[i] = snap

    for _, dim in ipairs(dims) do
        local lim = sc.limits[dim]
        if lim ~= nil and lim ~= cjson.null then
            local used = snap[dim]
            local rval = req[dim] or 0
            if (used + rval > lim + 1e-12) or (rval == 0 and lim > 0 and used >= lim) then
                local breach = {
                    scope_index = i,
                    scope = sc.key,
                    dimension = dim,
                    limit = lim,
                    used = used,
                    requested = rval,
                    retry_after = sc.reset_in,
                }
                if sc.on_exceed == "raise" then
                    return cjson.encode({
                        allowed = false,
                        breach = breach,
                        snapshots = snapshots,
                    })
                else
                    table.insert(soft_breaches, breach)
                    break
                end
            end
        end
    end
end

-- All hard scopes passed; commit reservations atomically.
local post_snapshots = {}
local res_buckets = {}
for i = 1, n do
    local ukey = KEYS[i]
    local sc = scopes[i]
    local new_cost = tonumber(redis.call("HINCRBYFLOAT", ukey, "cost_usd", req.cost_usd))
    local new_tokens = tonumber(redis.call("HINCRBY", ukey, "tokens", req.tokens))
    local new_in = tonumber(redis.call("HINCRBY", ukey, "input_tokens", req.input_tokens))
    local new_out = tonumber(redis.call("HINCRBY", ukey, "output_tokens", req.output_tokens))
    local new_req = tonumber(redis.call("HINCRBY", ukey, "requests", req.requests))
    local prev = redis.call(
        "HMGET", KEYS[n + i], "cost_usd", "tokens", "input_tokens", "output_tokens", "requests"
    )

    if sc.ttl ~= nil and sc.ttl ~= cjson.null and sc.ttl > 0 then
        local current_ttl = redis.call("TTL", ukey)
        if current_ttl < 0 then
            redis.call("EXPIRE", ukey, math.ceil(sc.ttl))
        end
    end

    post_snapshots[i] = {
        cost_usd = new_cost + ((tonumber(prev[1]) or 0) * sc.weight),
        tokens = new_tokens + ((tonumber(prev[2]) or 0) * sc.weight),
        input_tokens = new_in + ((tonumber(prev[3]) or 0) * sc.weight),
        output_tokens = new_out + ((tonumber(prev[4]) or 0) * sc.weight),
        requests = new_req + ((tonumber(prev[5]) or 0) * sc.weight),
    }
    res_buckets[i] = {
        ukey = ukey,
        scope = sc.key,
        reset_in = sc.reset_in,
    }
end

redis.call("SET", res_key, cjson.encode({
    buckets = res_buckets,
    reservation = req,
}), "EX", res_ttl)

return cjson.encode({
    allowed = true,
    soft_breaches = soft_breaches,
    snapshots = post_snapshots,
})
"""

# Atomic commit script: replaces reserved amounts with actual usage.
# KEYS: [reservation_key]
# ARGV: [actual_json]
_COMMIT_LUA = """
local res_key = KEYS[1]
local raw_res = redis.call("GET", res_key)
if not raw_res then
    return cjson.encode({found = false, snapshots = {}})
end
redis.call("DEL", res_key)

local res = cjson.decode(raw_res)
local actual = cjson.decode(ARGV[1])
local prev = res.reservation
local buckets = res.buckets

local d_cost = (actual.cost_usd or 0) - (prev.cost_usd or 0)
local d_tokens = (actual.tokens or 0) - (prev.tokens or 0)
local d_in = (actual.input_tokens or 0) - (prev.input_tokens or 0)
local d_out = (actual.output_tokens or 0) - (prev.output_tokens or 0)
local d_req = (actual.requests or 0) - (prev.requests or 0)

local snapshots = {}
for i = 1, #buckets do
    local ukey = buckets[i].ukey
    if redis.call("EXISTS", ukey) == 0 then
        snapshots[i] = {
            scope = buckets[i].scope,
            cost_usd = 0,
            tokens = 0,
            input_tokens = 0,
            output_tokens = 0,
            requests = 0,
            reset_in = buckets[i].reset_in,
        }
    else
        local new_cost = tonumber(redis.call("HINCRBYFLOAT", ukey, "cost_usd", d_cost))
        local new_tokens = tonumber(redis.call("HINCRBY", ukey, "tokens", d_tokens))
        local new_in = tonumber(redis.call("HINCRBY", ukey, "input_tokens", d_in))
        local new_out = tonumber(redis.call("HINCRBY", ukey, "output_tokens", d_out))
        local new_req = tonumber(redis.call("HINCRBY", ukey, "requests", d_req))
        snapshots[i] = {
            scope = buckets[i].scope,
            cost_usd = math.max(0, new_cost),
            tokens = math.max(0, new_tokens),
            input_tokens = math.max(0, new_in),
            output_tokens = math.max(0, new_out),
            requests = math.max(0, new_req),
            reset_in = buckets[i].reset_in,
        }
    end
end

return cjson.encode({found = true, snapshots = snapshots})
"""

# Atomic release script: subtracts reserved amounts and deletes reservation key.
# KEYS: [reservation_key]
_RELEASE_LUA = """
local res_key = KEYS[1]
local raw_res = redis.call("GET", res_key)
if not raw_res then
    return 0
end
redis.call("DEL", res_key)

local res = cjson.decode(raw_res)
local prev = res.reservation
local buckets = res.buckets

for i = 1, #buckets do
    local ukey = buckets[i].ukey
    if redis.call("EXISTS", ukey) ~= 0 then
        if (prev.cost_usd or 0) ~= 0 then
            redis.call("HINCRBYFLOAT", ukey, "cost_usd", -(prev.cost_usd or 0))
        end
        if (prev.tokens or 0) ~= 0 then
            redis.call("HINCRBY", ukey, "tokens", -(prev.tokens or 0))
        end
        if (prev.input_tokens or 0) ~= 0 then
            redis.call("HINCRBY", ukey, "input_tokens", -(prev.input_tokens or 0))
        end
        if (prev.output_tokens or 0) ~= 0 then
            redis.call("HINCRBY", ukey, "output_tokens", -(prev.output_tokens or 0))
        end
        if (prev.requests or 0) ~= 0 then
            redis.call("HINCRBY", ukey, "requests", -(prev.requests or 0))
        end
    end
end
return 1
"""


class RedisStore(QuotaStore):
    """Redis-backed quota store using atomic Lua scripts for multi-worker deployments.

    Redis rolling windows are a sliding-window counter approximation; the in-memory
    store tracks exact rolling usage.

    Pass either a sync `redis.Redis` client (for sync APIs) or an async
    `redis.asyncio.Redis` client (for async APIs), or both.
    """

    def __init__(
        self,
        client: Any = None,
        *,
        async_client: Any = None,
        key_prefix: str = "llm_quota",
        reservation_ttl: int = 300,
        clock: Callable[[], float] = time.time,
    ) -> None:
        """Initialize Redis clients, key namespace, reservation TTL, and clock."""
        if client is None and async_client is None:
            raise ValueError("Provide at least one of 'client' or 'async_client'")
        self._client = client
        self._async_client = async_client
        self._prefix = key_prefix
        self._reservation_ttl = reservation_ttl
        self._clock = clock

    def _bucket_key_and_reset(
        self,
        scope: str,
        policy: Policy,
        now: float,
    ) -> tuple[str, str, float, float | None, float | None]:
        window_seconds = policy.window_seconds
        if window_seconds is None:
            key = f"{self._prefix}:u:{scope}:lifetime"
            return key, key, 0.0, None, None
        bucket_id = int(now // window_seconds)
        elapsed = now - (bucket_id * window_seconds)
        reset_in = max(0.0, ((bucket_id + 1) * window_seconds) - now)
        rolling = policy.window_mode == "rolling"
        weight = 1.0 - (elapsed / window_seconds) if rolling else 0.0
        current = f"{self._prefix}:u:{scope}:{window_seconds:g}:{bucket_id}"
        previous = (
            f"{self._prefix}:u:{scope}:{window_seconds:g}:{bucket_id - 1}" if rolling else current
        )
        ttl = (2.0 * window_seconds + 5.0) if rolling else (reset_in + 5.0)
        return current, previous, weight, reset_in, ttl

    def _res_key(self, reservation_id: str) -> str:
        return f"{self._prefix}:r:{reservation_id}"

    def _build_reserve_args(
        self,
        scopes: Sequence[Scope],
        reservation: Reservation,
    ) -> tuple[str, list[str], str, list[float | None]]:
        now = self._clock()
        reservation_id = uuid.uuid4().hex
        current_keys: list[str] = []
        previous_keys: list[str] = []
        scope_payloads: list[dict[str, Any]] = []
        resets: list[float | None] = []

        for scope in scopes:
            ukey, pkey, weight, reset_in, ttl = self._bucket_key_and_reset(
                scope.key, scope.policy, now
            )
            current_keys.append(ukey)
            previous_keys.append(pkey)
            resets.append(reset_in)
            scope_payloads.append(
                {
                    "key": scope.key,
                    "on_exceed": scope.policy.on_exceed,
                    "reset_in": reset_in,
                    "ttl": ttl,
                    "weight": weight,
                    "limits": {
                        "cost_usd": scope.policy.max_cost_usd,
                        "tokens": scope.policy.max_tokens,
                        "input_tokens": scope.policy.max_input_tokens,
                        "output_tokens": scope.policy.max_output_tokens,
                        "requests": scope.policy.max_requests,
                    },
                }
            )

        keys = current_keys + previous_keys + [self._res_key(reservation_id)]
        payload = json.dumps(
            {
                "scopes": scope_payloads,
                "reservation_ttl": self._reservation_ttl,
                "reservation": {
                    "cost_usd": reservation.cost_usd,
                    "tokens": reservation.tokens,
                    "input_tokens": reservation.input_tokens,
                    "output_tokens": reservation.output_tokens,
                    "requests": reservation.requests,
                },
            }
        )
        return reservation_id, keys, payload, resets

    @staticmethod
    def _decode_json(raw: Any) -> dict[str, Any]:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        return cast(dict[str, Any], json.loads(raw))

    def _parse_reserve_result(
        self,
        reservation_id: str,
        scopes: Sequence[Scope],
        resets: list[float | None],
        raw_result: Any,
    ) -> ReserveResult:
        data = self._decode_json(raw_result)
        raw_snaps: list[dict[str, Any]] = data.get("snapshots", [])
        snapshots: dict[str, UsageSnapshot] = {}
        for idx, snap in enumerate(raw_snaps):
            sc = scopes[idx]
            snapshots[sc.key] = UsageSnapshot(
                scope=sc.key,
                cost_usd=float(snap.get("cost_usd", 0.0)),
                tokens=int(snap.get("tokens", 0)),
                input_tokens=int(snap.get("input_tokens", 0)),
                output_tokens=int(snap.get("output_tokens", 0)),
                requests=int(snap.get("requests", 0)),
                window_reset_in=resets[idx],
            )

        if not data.get("allowed", False):
            b = data["breach"]
            return ReserveResult(
                allowed=False,
                breach=Breach(
                    scope=b["scope"],
                    dimension=cast(Dimension, b["dimension"]),
                    limit=float(b["limit"]),
                    used=float(b["used"]),
                    requested=float(b["requested"]),
                    retry_after=float(b["retry_after"])
                    if b.get("retry_after") is not None
                    else None,
                ),
                snapshots=snapshots,
            )

        soft_breaches: list[tuple[Scope, Breach]] = []
        for b in data.get("soft_breaches", []):
            sc = scopes[int(b["scope_index"]) - 1]
            soft_breaches.append(
                (
                    sc,
                    Breach(
                        scope=b["scope"],
                        dimension=cast(Dimension, b["dimension"]),
                        limit=float(b["limit"]),
                        used=float(b["used"]),
                        requested=float(b["requested"]),
                        retry_after=(
                            float(b["retry_after"]) if b.get("retry_after") is not None else None
                        ),
                    ),
                )
            )

        return ReserveResult(
            allowed=True,
            reservation_id=reservation_id,
            soft_breaches=tuple(soft_breaches),
            snapshots=snapshots,
        )

    @staticmethod
    def _build_commit_payload(usage: Usage) -> str:
        return json.dumps(
            {
                "cost_usd": usage.cost_usd if usage.cost_usd is not None else 0.0,
                "tokens": usage.effective_total_tokens,
                "input_tokens": usage.input_tokens,
                "output_tokens": usage.output_tokens,
                "requests": usage.requests,
            }
        )

    def _parse_commit_result(self, raw_result: Any) -> dict[str, UsageSnapshot]:
        data = self._decode_json(raw_result)
        if not data.get("found"):
            return {}
        snapshots: dict[str, UsageSnapshot] = {}
        for snap in data.get("snapshots", []):
            snapshots[snap["scope"]] = UsageSnapshot(
                scope=snap["scope"],
                cost_usd=float(snap.get("cost_usd", 0.0)),
                tokens=int(snap.get("tokens", 0)),
                input_tokens=int(snap.get("input_tokens", 0)),
                output_tokens=int(snap.get("output_tokens", 0)),
                requests=int(snap.get("requests", 0)),
                window_reset_in=(
                    float(snap["reset_in"]) if snap.get("reset_in") is not None else None
                ),
            )
        return snapshots

    def _require_sync(self) -> Any:
        if self._client is None:
            raise RuntimeError("RedisStore was initialized without a sync 'client'")
        return self._client

    def _require_async(self) -> Any:
        if self._async_client is None:
            raise RuntimeError("RedisStore was initialized without an 'async_client'")
        return self._async_client

    # --- Sync API ---

    def reserve(self, scopes: Sequence[Scope], reservation: Reservation) -> ReserveResult:
        """Atomically reserve capacity for all scopes using a Redis Lua script."""
        client = self._require_sync()
        reservation_id, keys, payload, resets = self._build_reserve_args(scopes, reservation)
        raw = client.eval(_RESERVE_LUA, len(keys), *keys, payload)
        return self._parse_reserve_result(reservation_id, scopes, resets, raw)

    def commit(self, reservation_id: str, usage: Usage) -> dict[str, UsageSnapshot]:
        """Reconcile a reservation and return updated snapshots for its scopes."""
        client = self._require_sync()
        raw = client.eval(
            _COMMIT_LUA,
            1,
            self._res_key(reservation_id),
            self._build_commit_payload(usage),
        )
        return self._parse_commit_result(raw)

    def release(self, reservation_id: str) -> None:
        """Release a reservation using Redis."""
        client = self._require_sync()
        client.eval(_RELEASE_LUA, 1, self._res_key(reservation_id))

    def get_usage(self, scope: str, policy: Policy) -> UsageSnapshot:
        """Return current Redis usage for a scope and policy window."""
        client = self._require_sync()
        now = self._clock()
        ukey, pkey, weight, reset_in, _ = self._bucket_key_and_reset(scope, policy, now)
        raw = client.hmget(ukey, "cost_usd", "tokens", "input_tokens", "output_tokens", "requests")
        prev = client.hmget(pkey, "cost_usd", "tokens", "input_tokens", "output_tokens", "requests")
        values = [
            (float(raw[index]) if raw[index] is not None else 0.0)
            + ((float(prev[index]) if prev[index] is not None else 0.0) * weight)
            for index in range(5)
        ]
        return UsageSnapshot(
            scope=scope,
            cost_usd=values[0],
            tokens=int(values[1]),
            input_tokens=int(values[2]),
            output_tokens=int(values[3]),
            requests=int(values[4]),
            window_reset_in=reset_in,
        )

    def reset(self, scope: str | None = None) -> None:
        """Delete one exact scope's buckets, or all keys under the configured prefix."""
        client = self._require_sync()
        if scope is None:
            keys = list(client.scan_iter(match=f"{self._prefix}:*"))
        else:
            literal_prefix = f"{self._prefix}:u:{scope}:"
            escaped_scope = _escape_glob(scope)
            pattern = f"{self._prefix}:u:{escaped_scope}:*"
            keys = _scoped_bucket_keys(client.scan_iter(match=pattern), literal_prefix)
        if keys:
            client.delete(*keys)

    # --- Async API ---

    async def areserve(self, scopes: Sequence[Scope], reservation: Reservation) -> ReserveResult:
        """Atomically reserve capacity for all scopes with the async Redis client."""
        client = self._require_async()
        reservation_id, keys, payload, resets = self._build_reserve_args(scopes, reservation)
        raw = await client.eval(_RESERVE_LUA, len(keys), *keys, payload)
        return self._parse_reserve_result(reservation_id, scopes, resets, raw)

    async def acommit(self, reservation_id: str, usage: Usage) -> dict[str, UsageSnapshot]:
        """Reconcile a reservation with actual usage using the async client."""
        client = self._require_async()
        raw = await client.eval(
            _COMMIT_LUA,
            1,
            self._res_key(reservation_id),
            self._build_commit_payload(usage),
        )
        return self._parse_commit_result(raw)

    async def arelease(self, reservation_id: str) -> None:
        """Release a reservation using the async Redis client."""
        client = self._require_async()
        await client.eval(_RELEASE_LUA, 1, self._res_key(reservation_id))

    async def aget_usage(self, scope: str, policy: Policy) -> UsageSnapshot:
        """Return current Redis usage for a scope and policy window asynchronously."""
        client = self._require_async()
        now = self._clock()
        ukey, pkey, weight, reset_in, _ = self._bucket_key_and_reset(scope, policy, now)
        raw = await client.hmget(
            ukey, "cost_usd", "tokens", "input_tokens", "output_tokens", "requests"
        )
        prev = await client.hmget(
            pkey, "cost_usd", "tokens", "input_tokens", "output_tokens", "requests"
        )
        values = [
            (float(raw[index]) if raw[index] is not None else 0.0)
            + ((float(prev[index]) if prev[index] is not None else 0.0) * weight)
            for index in range(5)
        ]
        return UsageSnapshot(
            scope=scope,
            cost_usd=values[0],
            tokens=int(values[1]),
            input_tokens=int(values[2]),
            output_tokens=int(values[3]),
            requests=int(values[4]),
            window_reset_in=reset_in,
        )

    async def areset(self, scope: str | None = None) -> None:
        """Delete one exact scope's buckets, or all keys under the prefix asynchronously."""
        client = self._require_async()
        if scope is None:
            keys = [k async for k in client.scan_iter(match=f"{self._prefix}:*")]
        else:
            literal_prefix = f"{self._prefix}:u:{scope}:"
            escaped_scope = _escape_glob(scope)
            pattern = f"{self._prefix}:u:{escaped_scope}:*"
            scanned_keys = [k async for k in client.scan_iter(match=pattern)]
            keys = _scoped_bucket_keys(scanned_keys, literal_prefix)
        if keys:
            await client.delete(*keys)
