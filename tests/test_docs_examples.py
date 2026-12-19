from __future__ import annotations

from llm_quota import Policy, QuotaGuard, Scope


def test_quickstart_example() -> None:
    guard = QuotaGuard()

    with guard.limit("user:42", max_cost_usd=1.00, max_tokens=50_000) as quota:
        response = {
            "model": "gpt-4o",
            "usage": {"input_tokens": 20, "output_tokens": 10, "total_tokens": 30},
        }
        quota.record(response)

    usage = guard.get_usage("user:42")
    assert usage.tokens == 30
    assert usage.cost_usd > 0


def test_multi_scope_example() -> None:
    guard = QuotaGuard()

    with guard.limit(
        scopes=[
            Scope("user:42", Policy(max_cost_usd=0.50)),
            Scope("org:example", Policy(max_cost_usd=20.00)),
        ]
    ) as quota:
        quota.record_usage(input_tokens=120, output_tokens=30, cost_usd=0.002)

    assert guard.get_usage("user:42").cost_usd == 0.002
    assert guard.get_usage("org:example").cost_usd == 0.002


def test_decorator_example() -> None:
    guard = QuotaGuard()

    @guard.limit(lambda user_id, prompt: f"user:{user_id}", max_requests=100)
    def answer(user_id: str, prompt: str) -> dict[str, object]:
        return {"usage": {"input_tokens": len(prompt), "output_tokens": 6}}

    answer("42", "Summarize this report")

    assert guard.get_usage("user:42").requests == 1
    assert guard.get_usage("user:42").input_tokens == len("Summarize this report")


def test_status_example() -> None:
    guard = QuotaGuard()
    policy = Policy(max_requests=3, window="1d")

    with guard.limit("user:42", policy=policy):
        pass

    current = guard.status("user:42", policy)

    assert current.usage.requests == 1
    assert current.remaining == {"requests": 2.0}
    assert current.exhausted is False
    assert current.reset_in is not None


def test_hooks_example() -> None:
    warnings = []
    events = []
    guard = QuotaGuard(on_warning=warnings.append, on_usage=events.append)

    with guard.limit("tenant:acme", max_tokens=10, warn_threshold=0.5) as quota:
        quota.record_usage(input_tokens=4, output_tokens=3)

    assert warnings[0].dimension == "tokens"
    assert warnings[0].ratio == 0.7
    assert events[0].scopes == ("tenant:acme",)
    assert events[0].usage.effective_total_tokens == 7
