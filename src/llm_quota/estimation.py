from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any


def estimate_tokens(prompt: str | Sequence[Mapping[str, Any]]) -> int:
    """Estimate tokens using four characters per token and four tokens per message."""
    if isinstance(prompt, str):
        return math.ceil(len(prompt) / 4)
    total = 0
    for message in prompt:
        content = message.get("content", "")
        if isinstance(content, str):
            total += math.ceil(len(content) / 4)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, Mapping) and isinstance(part.get("text"), str):
                    total += math.ceil(len(part["text"]) / 4)
        total += 4
    return total
