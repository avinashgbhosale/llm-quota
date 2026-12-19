from __future__ import annotations

from llm_quota import estimate_tokens


def test_estimate_text_and_message_parts() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcdefgh") == 2
    assert (
        estimate_tokens(
            [
                {"role": "user", "content": "abcdefgh"},
                {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "abcd"}, {"type": "image"}],
                },
            ]
        )
        == 11
    )
