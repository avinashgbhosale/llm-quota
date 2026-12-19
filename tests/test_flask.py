from __future__ import annotations

from flask import Flask

from llm_quota import Policy, QuotaGuard
from llm_quota.integrations.flask import FlaskQuota, current_quota


def test_error_handler_and_app_request_context() -> None:
    guard = QuotaGuard()
    app = Flask(__name__)
    extension = FlaskQuota(
        guard,
        app,
        scope_fn=lambda _request: "flask",
        policy=Policy(max_requests=1, window="1h"),
        exclude_paths=("/health",),
    )

    @app.get("/use")
    def use():
        context = current_quota()
        assert context is not None
        context.record_usage(input_tokens=2)
        return {"ok": True}

    @app.get("/health")
    def health():
        return {"ok": True}

    client = app.test_client()
    assert client.get("/use").status_code == 200
    response = client.get("/use")
    assert response.status_code == 429
    assert 1 <= int(response.headers["Retry-After"]) <= 3600
    assert response.json["dimension"] == "requests"
    assert client.get("/health").status_code == 200
    assert app.extensions["llm_quota"] is extension


def test_route_decorator_and_current_quota() -> None:
    guard = QuotaGuard()
    app = Flask(__name__)
    quota = FlaskQuota(guard, app)

    @app.get("/decorated")
    @quota.limit(lambda _request: "decorated", max_requests=1)
    def decorated():
        assert current_quota() is not None
        current_quota().record_usage(output_tokens=3)
        return {"ok": True}

    client = app.test_client()
    assert client.get("/decorated").status_code == 200
    assert guard.get_usage("decorated").output_tokens == 3
    assert client.get("/decorated").status_code == 429
