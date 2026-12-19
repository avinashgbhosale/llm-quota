# Pre-flight estimation

`QuotaGuard.limit` can estimate a prompt before a model call. The built-in
heuristic uses `ceil(len(text) / 4)` for each text piece and adds four tokens
per message. Message content may be a string or a list of parts with `text`
values.

```python
with guard.limit(
    "user:42",
    prompt=[{"role": "user", "content": "Summarize this report"}],
    max_completion_tokens=800,
    model="gpt-4o",
) as quota:
    response = call_model()
    quota.record(response)
```

When a model has a registered price, the estimated input and output tokens
also provide an estimated cost. An explicit `estimated_cost_usd` can supply
the estimate directly.

!!! warning "Per-call output estimate vs. policy limit"

    `max_completion_tokens` is a per-call output ceiling used to reserve a
    worst-case amount before the call. `max_output_tokens` is the policy's
    accumulated output-token limit for the window. Do not use the policy limit
    as the per-call completion estimate.

## Custom token counter

Pass `token_counter(text)` to `QuotaGuard` to replace the character heuristic
for each text piece. The counter is user-supplied; `tiktoken` is an optional
dependency, not part of the core package.

```python
import tiktoken
from llm_quota import QuotaGuard

encoding = tiktoken.encoding_for_model("gpt-4o")
guard = QuotaGuard(token_counter=lambda text: len(encoding.encode(text)))
```

For message prompts, the custom counter is called for each text segment and
the four-token per-message overhead is still added.

## Explicit estimate precedence

Explicit estimates win over derived values:

- `estimated_input_tokens` overrides prompt estimation.
- `estimated_output_tokens` overrides `max_completion_tokens`.
- `estimated_tokens` overrides the sum of estimated input and output tokens.
- `estimated_cost_usd` overrides cost derived from the model's pricing entry.

If an estimate is omitted, the prompt and completion ceiling are used when
provided. The `max_output_tokens` policy limit is never used as a per-call
estimate.
