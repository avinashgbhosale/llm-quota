from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

from llm_quota.exceptions import BudgetExceededError


def error_payload(exc: BudgetExceededError) -> dict[str, Any]:
    return {
        "detail": str(exc),
        "scope": exc.scope,
        "dimension": exc.dimension,
        "limit": exc.limit,
        "used": exc.used,
        "requested": exc.requested,
        "retry_after": exc.retry_after,
    }


def retry_after_headers(exc: BudgetExceededError) -> dict[str, str]:
    if exc.retry_after is None:
        return {}
    return {"Retry-After": str(max(1, math.ceil(exc.retry_after)))}


def path_excluded(path: str, exclude_paths: Sequence[str]) -> bool:
    return any(path.startswith(prefix) for prefix in exclude_paths)
