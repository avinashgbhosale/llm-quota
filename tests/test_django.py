from __future__ import annotations

import django
from django.conf import settings
from django.http import JsonResponse
from django.test import Client, override_settings
from django.urls import path

from llm_quota import BudgetExceededError, Policy, QuotaGuard
from llm_quota.integrations.django import quota_limit

test_guard = QuotaGuard()


def request_scope(_request):
    return "django-tenant"


def dotted_scope(_request):
    return "dotted-tenant"


if not settings.configured:
    settings.configure(
        SECRET_KEY="test",
        ROOT_URLCONF=__name__,
        ALLOWED_HOSTS=["testserver"],
        MIDDLEWARE=["llm_quota.integrations.django.QuotaMiddleware"],
        LLM_QUOTA={
            "GUARD": test_guard,
            "SCOPE_FN": request_scope,
            "POLICY": Policy(max_requests=1, window="1h"),
            "EXCLUDE_PATHS": ["/health", "/explode", "/decorated"],
            "LIMIT_KWARGS": {},
        },
        DEFAULT_CHARSET="utf-8",
    )

django.setup()


def limited_view(request):
    request.llm_quota.record_usage(input_tokens=2)
    return JsonResponse({"ok": True})


def explode_view(_request):
    raise BudgetExceededError(
        scope="view",
        dimension="tokens",
        limit=1,
        used=1,
        requested=1,
    )


@quota_limit(
    scope_fn=request_scope,
    guard=test_guard,
    max_requests=1,
)
def decorated_view(request):
    request.llm_quota.record_usage(output_tokens=3)
    return JsonResponse({"ok": True})


def health_view(_request):
    return JsonResponse({"ok": True})


urlpatterns = [
    path("limited", limited_view),
    path("explode", explode_view),
    path("decorated", decorated_view),
    path("health", health_view),
]


def test_middleware_limit_and_view_exception() -> None:
    test_guard.reset()
    client = Client()
    assert client.get("/limited").status_code == 200
    rejected = client.get("/limited")
    assert rejected.status_code == 429
    assert 1 <= int(rejected["Retry-After"]) <= 3600
    assert rejected.json()["dimension"] == "requests"

    error = client.get("/explode")
    assert error.status_code == 429
    assert error.json()["scope"] == "view"


def test_decorator_and_request_context() -> None:
    test_guard.reset()
    client = Client()
    assert client.get("/decorated").status_code == 200
    assert (
        test_guard.get_usage("django-tenant", Policy(max_requests=1, window="1h")).output_tokens
        == 3
    )
    assert client.get("/health").status_code == 200


def test_dotted_path_settings() -> None:
    test_guard.reset()
    config = {
        "GUARD": f"{__name__}.test_guard",
        "SCOPE_FN": f"{__name__}.dotted_scope",
        "POLICY": None,
        "EXCLUDE_PATHS": [],
        "LIMIT_KWARGS": {"max_requests": 1},
    }
    with override_settings(LLM_QUOTA=config):
        response = Client().get("/limited")
    assert response.status_code == 200
    assert test_guard.get_usage("dotted-tenant").requests == 1
