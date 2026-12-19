from flask import Flask

from llm_quota import Policy, QuotaGuard
from llm_quota.integrations.flask import FlaskQuota, current_quota

app = Flask(__name__)
FlaskQuota(
    QuotaGuard(),
    app,
    scope_fn=lambda request: f"tenant:{request.headers.get('X-Tenant', 'demo')}",
    policy=Policy(max_requests=100),
)


@app.post("/chat")
def chat():
    current_quota().record_usage(input_tokens=3, output_tokens=5)
    return {"message": "fake response"}


if __name__ == "__main__":
    app.run()
