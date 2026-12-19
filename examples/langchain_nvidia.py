import os

from langchain_nvidia_ai_endpoints import ChatNVIDIA

from llm_quota import QuotaGuard

if not os.environ.get("NVIDIA_API_KEY"):
    raise SystemExit("Set NVIDIA_API_KEY to run this example.")

guard = QuotaGuard()
model_name = "nvidia/llama-3.3-nemotron-super-49b"
model = ChatNVIDIA(model=model_name)

with guard.limit(
    "user:demo",
    model=model_name,
    prompt="Give me a one-sentence greeting.",
    max_completion_tokens=64,
) as quota:
    response = model.invoke("Give me a one-sentence greeting.")
    quota.record(response)

print(guard.get_usage("user:demo"))
