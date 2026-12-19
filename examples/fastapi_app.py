from fastapi import FastAPI, Request

from llm_quota import Policy, QuotaGuard
from llm_quota.integrations.fastapi import get_quota, setup

app = FastAPI()
setup(
    app,
    QuotaGuard(),
    scope_fn=lambda request: f"tenant:{request.headers.get('x-tenant', 'demo')}",
    policy=Policy(max_requests=100),
)


@app.post("/chat")
async def chat(request: Request):
    quota = get_quota(request)
    quota.record_usage(input_tokens=3, output_tokens=5)
    return {"message": "fake response"}
