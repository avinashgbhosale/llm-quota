from llm_quota import QuotaGuard

guard = QuotaGuard()

with guard.limit("user:demo", max_cost_usd=1.0) as quota:
    response = {"usage": {"input_tokens": 12, "output_tokens": 8, "cost_usd": 0.002}}
    quota.record(response, model="demo-model")

print(guard.get_usage("user:demo"))
