from typing import Annotated

from fastapi import Depends, FastAPI, Request
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient

from llm_quota import Policy, QuotaGuard
from llm_quota.guard import LimitContext
from llm_quota.integrations.fastapi import (
    get_quota,
    quota_dependency,
    setup,
)


def test_dependency_and_setup_exception_handler() -> None:
    guard = QuotaGuard()
    app = FastAPI()
    setup(app, guard)
    dependency = quota_dependency(guard, scope_fn=lambda request: "dependency")

    @app.get("/use")
    async def use(ctx: Annotated[LimitContext, Depends(dependency)]):
        ctx.record_usage(input_tokens=2, output_tokens=1)
        return {"ok": True}

    response = TestClient(app).get("/use")
    assert response.status_code == 200
    assert guard.get_usage("dependency").tokens == 3


def test_middleware_429_exclusions_and_request_context() -> None:
    guard = QuotaGuard()
    app = FastAPI()
    setup(
        app,
        guard,
        scope_fn=lambda request: "tenant",
        policy=Policy(max_requests=1, window="1h"),
        exclude_paths=("/health",),
    )

    @app.get("/call")
    async def call(request: Request):
        context = get_quota(request)
        assert context is not None
        context.record({"usage": {"input_tokens": 4}})
        return {"ok": True}

    @app.get("/health/live")
    async def health():
        return {"ok": True}

    client = TestClient(app)
    first = client.get("/call")
    assert first.status_code == 200
    assert guard.get_usage("tenant", Policy(max_requests=1, window="1h")).tokens == 4
    rejected = client.get("/call")
    assert rejected.status_code == 429
    assert 1 <= int(rejected.headers["Retry-After"]) <= 3600
    assert rejected.json()["dimension"] == "requests"
    assert client.get("/health/live").status_code == 200


def test_streaming_response_keeps_context_open_through_body() -> None:
    guard = QuotaGuard()
    app = FastAPI()
    setup(app, guard, scope_fn=lambda request: "stream")

    @app.get("/stream")
    async def stream(request: Request):
        async def body():
            yield b"one"
            request.state.llm_quota.record_usage(input_tokens=2, output_tokens=3)
            yield b"two"

        return StreamingResponse(body())

    response = TestClient(app).get("/stream")
    assert response.text == "onetwo"
    assert guard.get_usage("stream").tokens == 5
