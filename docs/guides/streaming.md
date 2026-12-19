# Streaming

`LimitContext.wrap_stream` and `wrap_astream` yield the source chunks unchanged
while observing usage. Use them inside the matching quota context.

```python
from llm_quota import QuotaGuard

guard = QuotaGuard()
stream = [{"usage": {"input_tokens": 20, "output_tokens": 5}}]

with guard.limit("user:42", estimated_cost_usd=0.10) as quota:
    for chunk in quota.wrap_stream(stream):
        print(chunk)
```

For an async iterable, use `async for` with `wrap_astream` inside an async
context:

```python
async with guard.limit("user:42", estimated_cost_usd=0.10) as quota:
    async for chunk in quota.wrap_astream(async_stream):
        print(chunk)
```

## Merging partial usage

The wrapper tries `extract_usage(chunk)`. If that returns no usage, it also
checks a `message` attribute or dictionary key, as used by message-start
events. Partial usage is merged by the maximum observed value per field, not
summed. This supports cumulative output counters and input/output counts that
arrive on separate chunks. The last non-empty model name is retained.

The wrapper records the merged usage in its `finally` block. The context closes
tracked wrappers on exit, so a consumer's early `break` still reconciles usage
already received. Async iteration is also closed on context exit or
cancellation.

## Missing usage

`on_missing_usage="reservation"` is the default. If no chunk contains usage,
the reserved estimates are charged. Set `on_missing_usage="chunks"` to record
the reserved input estimate and the number of yielded chunks as output tokens.

## OpenAI

Ask the API to include usage in the final stream chunk:
install the OpenAI SDK and set `OPENAI_API_KEY` before running this example.

```python
from openai import OpenAI
from llm_quota import QuotaGuard

client = OpenAI()
guard = QuotaGuard()

with guard.limit("user:42", model="gpt-4o") as quota:
    stream = client.chat.completions.create(
        model="gpt-4o",
        messages=[{"role": "user", "content": "Explain quota reservations."}],
        stream=True,
        stream_options={"include_usage": True},
    )
    for chunk in quota.wrap_stream(stream):
        print(chunk.choices[0].delta.content or "", end="")
```

## Anthropic

Anthropic streams include usage in message events. The wrapper checks the
`message` field on events such as `message_start` and merges later usage
updates. Install the Anthropic SDK and set `ANTHROPIC_API_KEY` before running
this example:

```python
from anthropic import Anthropic
from llm_quota import QuotaGuard

client = Anthropic()
guard = QuotaGuard()

with guard.limit("user:42", model="claude-sonnet-4") as quota:
    with client.messages.stream(
        model="claude-sonnet-4",
        max_tokens=256,
        messages=[{"role": "user", "content": "Explain quota reservations."}],
    ) as stream:
        for event in quota.wrap_stream(stream):
            if event.type == "content_block_delta":
                print(event.delta.text, end="")
```
