from __future__ import annotations

from llm_quota import InMemoryStore, QuotaGuard


class Clock:
    def __init__(self) -> None:
        self.value = 0.0

    def __call__(self) -> float:
        return self.value


def test_reset_only_clears_exact_scope() -> None:
    guard = QuotaGuard(store=InMemoryStore())
    with guard.limit("tenant:1"):
        pass
    with guard.limit("tenant:1:agent"):
        pass

    guard.reset("tenant:1")

    assert guard.get_usage("tenant:1").requests == 0
    assert guard.get_usage("tenant:1:agent").requests == 1


def test_committed_fixed_entries_are_compacted() -> None:
    store = InMemoryStore()
    guard = QuotaGuard(store=store)
    for _ in range(1_000):
        with guard.limit("fixed", window=60):
            pass

    buckets = [
        entries for key, entries in store._buckets.items() if key[:3] == ("fixed", "fixed", 60.0)
    ]
    assert len(buckets) == 1
    assert len(buckets[0]) <= 2


def test_old_fixed_buckets_are_pruned_on_reserve() -> None:
    clock = Clock()
    store = InMemoryStore(clock=clock)
    guard = QuotaGuard(store=store)

    for bucket_id in range(5):
        clock.value = bucket_id * 10
        with guard.limit("windowed", max_requests=1, window=10):
            pass

    assert list(store._buckets) == [("windowed", "fixed", 10.0, 4)]
