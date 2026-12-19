from __future__ import annotations

from llm_quota.estimation import estimate_tokens
from llm_quota.exceptions import BudgetExceededError, Dimension, QuotaError
from llm_quota.extractors import UsageExtractor, extract_usage
from llm_quota.guard import LimitContext, QuotaGuard, WarningHook
from llm_quota.pricing import DEFAULT_MODEL_PRICES, ModelPrice, PricingRegistry
from llm_quota.stores.base import QuotaStore
from llm_quota.stores.memory import InMemoryStore
from llm_quota.stores.redis import RedisStore
from llm_quota.types import (
    Breach,
    ExceedAction,
    Policy,
    QuotaStatus,
    Reservation,
    ReserveResult,
    Scope,
    Usage,
    UsageEvent,
    UsageSnapshot,
    WarningEvent,
    WindowMode,
    WindowSpec,
    parse_window,
)

__version__ = "0.1.0"

__all__ = [
    "DEFAULT_MODEL_PRICES",
    "Breach",
    "BudgetExceededError",
    "Dimension",
    "ExceedAction",
    "InMemoryStore",
    "LimitContext",
    "ModelPrice",
    "Policy",
    "PricingRegistry",
    "QuotaError",
    "QuotaGuard",
    "QuotaStatus",
    "QuotaStore",
    "RedisStore",
    "Reservation",
    "ReserveResult",
    "Scope",
    "Usage",
    "UsageEvent",
    "UsageExtractor",
    "UsageSnapshot",
    "WarningEvent",
    "WarningHook",
    "WindowMode",
    "WindowSpec",
    "__version__",
    "estimate_tokens",
    "extract_usage",
    "parse_window",
]
