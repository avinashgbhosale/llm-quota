from llm_quota import QuotaGuard

guard = QuotaGuard()
chunks = [
    {"choices": [{"delta": {"content": "Hello"}}]},
    {"choices": [{"delta": {"content": " world"}}]},
    {"choices": [], "usage": {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6}},
]

with guard.limit(
    "user:demo",
    prompt="Say hello",
    max_completion_tokens=32,
    model="gpt-4o",
) as quota:
    for chunk in quota.wrap_stream(chunks):
        print(chunk)

print(guard.get_usage("user:demo"))
