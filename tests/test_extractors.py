from __future__ import annotations

from types import SimpleNamespace

from llm_quota import Usage, extract_usage


def test_openai_object() -> None:
    response = SimpleNamespace(
        model="gpt-4o",
        usage=SimpleNamespace(
            prompt_tokens=12,
            completion_tokens=8,
            total_tokens=20,
            prompt_tokens_details=SimpleNamespace(cached_tokens=3),
        ),
    )
    assert extract_usage(response) == Usage(
        input_tokens=12,
        output_tokens=8,
        total_tokens=20,
        cached_input_tokens=3,
        model="gpt-4o",
    )


def test_anthropic_dict_and_langchain() -> None:
    assert extract_usage(
        {"usage": {"input_tokens": 10, "output_tokens": 4, "cache_read_input_tokens": 2}}
    ) == Usage(input_tokens=12, output_tokens=4, cached_input_tokens=2)
    assert extract_usage(
        SimpleNamespace(
            usage=SimpleNamespace(
                input_tokens=100,
                output_tokens=5,
                cache_read_input_tokens=900,
                cache_creation_input_tokens=0,
            )
        )
    ) == Usage(input_tokens=1_000, output_tokens=5, cached_input_tokens=900)
    assert extract_usage(
        {
            "usage": {
                "input_tokens": 100,
                "output_tokens": 5,
                "cache_read_input_tokens": 900,
                "cache_creation_input_tokens": 100,
            }
        }
    ) == Usage(input_tokens=1_100, output_tokens=5, cached_input_tokens=900)
    assert extract_usage(
        SimpleNamespace(
            usage_metadata={"input_tokens": 5, "output_tokens": 6, "total_tokens": 11},
            response_metadata={"model_name": "chat-model"},
        )
    ) == Usage(input_tokens=5, output_tokens=6, total_tokens=11, model="chat-model")


def test_passthrough_unknown_and_none() -> None:
    usage = Usage(input_tokens=2)
    assert extract_usage(usage) is usage
    assert extract_usage(None) is None
    assert extract_usage(object()) is None
