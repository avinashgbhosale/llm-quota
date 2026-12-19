from __future__ import annotations

import pytest

from llm_quota import Policy, parse_window


@pytest.mark.parametrize(
    ("value", "expected"),
    [("30s", 30.0), ("1m", 60.0), ("2h", 7200.0), ("1d", 86400.0), (15, 15.0)],
)
def test_parse_window(value: str | int, expected: float) -> None:
    assert parse_window(value) == expected


@pytest.mark.parametrize("value", ["session", "lifetime", "forever", None])
def test_parse_window_lifetime(value: str | None) -> None:
    assert parse_window(value) is None


@pytest.mark.parametrize("value", ["", "0s", "-1h", "hour", 0])
def test_parse_window_invalid(value: str | int) -> None:
    with pytest.raises(ValueError):
        parse_window(value)


def test_policy_validation() -> None:
    with pytest.raises(ValueError, match="fallback_model"):
        Policy(on_exceed="fallback")
    with pytest.raises(ValueError, match="warn_threshold"):
        Policy(warn_threshold=0)
    with pytest.raises(ValueError, match="max_requests"):
        Policy(max_requests=-1)
    with pytest.raises(ValueError, match="window_mode"):
        Policy(window_mode="invalid")
