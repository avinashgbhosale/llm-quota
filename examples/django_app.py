import django
from django.conf import settings
from django.http import JsonResponse
from django.urls import path

from llm_quota import Policy, QuotaGuard

guard = QuotaGuard()


def scope_fn(request):
    return f"tenant:{request.headers.get('X-Tenant', 'demo')}"


if not settings.configured:
    settings.configure(
        SECRET_KEY="example",
        ROOT_URLCONF=__name__,
        ALLOWED_HOSTS=["*"],
        MIDDLEWARE=["llm_quota.integrations.django.QuotaMiddleware"],
        LLM_QUOTA={
            "GUARD": guard,
            "SCOPE_FN": scope_fn,
            "POLICY": Policy(max_requests=100),
            "EXCLUDE_PATHS": [],
            "LIMIT_KWARGS": {},
        },
    )

django.setup()


def chat(request):
    request.llm_quota.record_usage(input_tokens=3, output_tokens=5)
    return JsonResponse({"message": "fake response"})


urlpatterns = [path("chat", chat)]


if __name__ == "__main__":
    from django.core.management import execute_from_command_line

    execute_from_command_line()
