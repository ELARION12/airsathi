"""GenAI provider adapters (SDKs replaced by fakes, plus the real SDKs offline) and selection."""

from __future__ import annotations

import logging
import socket
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx
import httpx2
import pytest
from google import genai
from google.genai import errors as genai_errors
from google.genai import types as genai_types
from pydantic import ValidationError

from app.config import Settings
from app.schemas import LLMPlan
from app.services.llm import (
    BACKUP_TIMEOUT_SECONDS,
    CLAUDE_BETAS,
    PLAN_MAX_TOKENS,
    AnthropicClient,
    ChatMessage,
    GeminiClient,
    LLMError,
    _claude_messages,
    build_llm_client,
)
from tests.conftest import make_llm_plan

MESSAGES = [
    ChatMessage(role="user", content="Is it safe to run today?"),
    ChatMessage(role="assistant", content="Only between 1 and 3 PM."),
    ChatMessage(role="user", content="And for my kids?"),
]


class FakeCall:
    """An async SDK method that records kwargs and returns or raises a preset result."""

    def __init__(self, result: Any = None, error: Exception | None = None) -> None:
        self.result = result
        self.error = error
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.result


def validation_error() -> ValidationError:
    try:
        LLMPlan.model_validate({})
    except ValidationError as exc:
        return exc
    raise AssertionError("expected a ValidationError")


def claude(parse: FakeCall | None = None, create: FakeCall | None = None) -> AnthropicClient:
    client = AnthropicClient("test-key", model="claude-opus-5-5", effort="low", timeout=5)
    closed = FakeCall()
    client._client = SimpleNamespace(  # type: ignore[assignment]
        beta=SimpleNamespace(messages=SimpleNamespace(parse=parse, create=create)),
        close=closed,
    )
    return client


def gemini(generate: FakeCall, fallback_model: str | None = None) -> GeminiClient:
    client = GeminiClient(
        "test-key", model="gemini-3.5-flash-lite", timeout=5, fallback_model=fallback_model
    )
    client._client = SimpleNamespace(  # type: ignore[assignment]
        aio=SimpleNamespace(models=SimpleNamespace(generate_content=generate), aclose=FakeCall())
    )
    return client


CONNECTION_ERROR = anthropic.APIConnectionError(
    request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
)
GEMINI_ERROR = genai_errors.APIError(503, {"error": {"message": "busy", "status": "UNAVAILABLE"}})


# ------------------------------------------------------------------ Claude


async def test_claude_plan_uses_structured_output_with_fallbacks() -> None:
    plan = make_llm_plan()
    parse = FakeCall(SimpleNamespace(stop_reason="end_turn", parsed_output=plan))
    assert await claude(parse=parse).generate_plan("system", "prompt") is plan
    kwargs = parse.calls[0]
    assert kwargs["model"] == "claude-opus-5-5"
    assert kwargs["output_format"] is LLMPlan
    assert kwargs["output_config"] == {"effort": "low"}
    assert kwargs["max_tokens"] == PLAN_MAX_TOKENS
    assert kwargs["betas"] == CLAUDE_BETAS
    assert kwargs["fallbacks"] == "default"
    assert kwargs["system"] == "system"
    assert kwargs["messages"] == [{"role": "user", "content": "prompt"}]
    assert "thinking" not in kwargs and "temperature" not in kwargs


@pytest.mark.parametrize(
    "result",
    [
        SimpleNamespace(stop_reason="refusal", parsed_output=make_llm_plan()),
        SimpleNamespace(stop_reason="max_tokens", parsed_output=None),
    ],
)
async def test_claude_plan_refusal_or_empty(result: Any) -> None:
    with pytest.raises(LLMError):
        await claude(parse=FakeCall(result)).generate_plan("s", "p")


@pytest.mark.parametrize("error", [CONNECTION_ERROR, validation_error()])
async def test_claude_plan_errors_become_llm_errors(error: Exception) -> None:
    with pytest.raises(LLMError, match="Claude plan request failed"):
        await claude(parse=FakeCall(error=error)).generate_plan("s", "p")


async def test_claude_answer_joins_text_blocks_only() -> None:
    content = [
        SimpleNamespace(type="thinking", thinking="hidden reasoning"),
        SimpleNamespace(type="text", text="Keep the kids in "),
        SimpleNamespace(type="text", text="until 1 PM. "),
    ]
    create = FakeCall(SimpleNamespace(stop_reason="end_turn", content=content))
    assert await claude(create=create).answer("sys", MESSAGES) == "Keep the kids in until 1 PM."
    assert [m["role"] for m in create.calls[0]["messages"]] == ["user", "assistant", "user"]
    assert create.calls[0]["fallbacks"] == "default"


@pytest.mark.parametrize(
    ("result", "error"),
    [
        (SimpleNamespace(stop_reason="end_turn", content=[]), None),
        (
            SimpleNamespace(
                stop_reason="refusal", content=[SimpleNamespace(type="text", text="x")]
            ),
            None,
        ),
        (None, CONNECTION_ERROR),
    ],
)
async def test_claude_answer_failures(result: Any, error: Exception | None) -> None:
    with pytest.raises(LLMError):
        await claude(create=FakeCall(result, error)).answer("sys", MESSAGES)


async def test_claude_close() -> None:
    client = claude()
    await client.aclose()
    assert len(client._client.close.calls) == 1  # type: ignore[attr-defined]


def test_claude_message_conversion() -> None:
    assert _claude_messages(MESSAGES) == [
        {"role": "user", "content": "Is it safe to run today?"},
        {"role": "assistant", "content": "Only between 1 and 3 PM."},
        {"role": "user", "content": "And for my kids?"},
    ]


# ------------------------------------------------------------------ Gemini


async def test_gemini_plan_uses_response_schema() -> None:
    plan = make_llm_plan()
    generate = FakeCall(SimpleNamespace(parsed=plan, text=None))
    assert await gemini(generate).generate_plan("system", "prompt") is plan
    config = generate.calls[0]["config"]
    assert config.response_schema is LLMPlan
    assert config.response_mime_type == "application/json"
    assert config.system_instruction == "system"


async def test_gemini_plan_falls_back_to_parsing_text() -> None:
    plan = make_llm_plan()
    generate = FakeCall(SimpleNamespace(parsed=None, text=plan.model_dump_json()))
    assert await gemini(generate).generate_plan("s", "p") == plan


@pytest.mark.parametrize(
    ("result", "error"),
    [
        (SimpleNamespace(parsed=None, text="not json"), None),
        (SimpleNamespace(parsed=None, text=None), None),
        (None, GEMINI_ERROR),
        (None, httpx.ReadTimeout("slow")),
        (None, httpx2.ConnectError("refused")),
    ],
)
async def test_gemini_plan_failures(result: Any, error: Exception | None) -> None:
    with pytest.raises(LLMError):
        await gemini(FakeCall(result, error)).generate_plan("s", "p")


async def test_gemini_answer_maps_roles() -> None:
    generate = FakeCall(SimpleNamespace(text="  Stay in after 8 PM.  "))
    assert await gemini(generate).answer("sys", MESSAGES) == "Stay in after 8 PM."
    contents = generate.calls[0]["contents"]
    assert [c.role for c in contents] == ["user", "model", "user"]
    assert contents[2].parts[0].text == "And for my kids?"


@pytest.mark.parametrize(
    ("result", "error"),
    [
        (SimpleNamespace(text="   "), None),
        (None, GEMINI_ERROR),
        (None, httpx.ReadTimeout("slow")),
        (None, httpx2.ConnectError("refused")),
    ],
)
async def test_gemini_answer_failures(result: Any, error: Exception | None) -> None:
    with pytest.raises(LLMError):
        await gemini(FakeCall(result, error)).answer("sys", MESSAGES)


async def test_gemini_close() -> None:
    client = gemini(FakeCall())
    await client.aclose()
    assert len(client._client.aio.aclose.calls) == 1  # type: ignore[attr-defined]


# ------------------------------------------------------------------ Gemini backup model

BACKUP = "gemini-3.1-flash-lite"


class FakeSequence(FakeCall):
    """An async SDK method that returns or raises each preset outcome in turn."""

    def __init__(self, *outcomes: Any) -> None:
        super().__init__()
        self.outcomes = list(outcomes)

    async def __call__(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


async def test_gemini_plan_retries_once_on_the_backup_model(
    caplog: pytest.LogCaptureFixture,
) -> None:
    plan = make_llm_plan()
    generate = FakeSequence(GEMINI_ERROR, SimpleNamespace(parsed=plan, text=None))
    with caplog.at_level(logging.WARNING):
        assert await gemini(generate, BACKUP).generate_plan("system", "prompt") is plan
    main, backup = generate.calls
    assert (main["model"], backup["model"]) == ("gemini-3.5-flash-lite", BACKUP)
    assert backup["contents"] == main["contents"] == "prompt"
    assert backup["config"].response_schema is LLMPlan
    assert main["config"].http_options is None  # the main model keeps the client's own limit
    assert backup["config"].http_options.timeout == 5_000  # capped at the client's 5 s
    assert f"trying backup model {BACKUP}" in caplog.text


async def test_gemini_answer_uses_the_backup_model_after_a_network_error() -> None:
    generate = FakeSequence(httpx2.ConnectError("refused"), SimpleNamespace(text="Stay in."))
    assert await gemini(generate, BACKUP).answer("sys", MESSAGES) == "Stay in."
    assert [call["model"] for call in generate.calls] == ["gemini-3.5-flash-lite", BACKUP]


async def test_gemini_names_both_models_when_the_backup_also_fails() -> None:
    quota = genai_errors.APIError(
        429, {"error": {"message": "quota", "status": "RESOURCE_EXHAUSTED"}}
    )
    generate = FakeSequence(GEMINI_ERROR, quota)
    expected = (
        r"gemini-3\.5-flash-lite: APIError \(HTTP 503\); "
        r"gemini-3\.1-flash-lite: APIError \(HTTP 429\)"
    )
    with pytest.raises(LLMError, match=expected) as caught:
        await gemini(generate, BACKUP).generate_plan("s", "p")
    assert caught.value.__cause__ is quota


async def test_gemini_without_a_backup_tries_only_once() -> None:
    generate = FakeSequence(GEMINI_ERROR)
    with pytest.raises(LLMError, match=r"gemini-3\.5-flash-lite: APIError \(HTTP 503\)\)$"):
        await gemini(generate).answer("sys", MESSAGES)
    assert len(generate.calls) == 1


def test_gemini_backup_time_limit_is_capped() -> None:
    client = GeminiClient("k", model="main", timeout=60, fallback_model="backup")
    assert client._backup_http_options.timeout == int(BACKUP_TIMEOUT_SECONDS * 1000)


@pytest.mark.parametrize("backup", [None, "", "   ", "gemini-3.5-flash-lite"])
def test_gemini_backup_is_off_when_blank_or_the_main_model(backup: str | None) -> None:
    client = GeminiClient("k", model="gemini-3.5-flash-lite", timeout=5, fallback_model=backup)
    assert client.fallback_model is None


# ------------------------------------------------------------------ real SDKs, offline


def unreachable_url() -> str:
    """A localhost URL nothing listens on, so the real SDKs fail fast without any network."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    return f"http://127.0.0.1:{port}"


async def test_real_sdks_map_an_unreachable_provider_to_llm_error() -> None:
    # Regression: the fakes above raised httpx errors, but google-genai really sends through
    # httpx2, so an unreachable Gemini escaped as httpx2.ConnectError and failed the request
    # with a 500 instead of falling back to the rules engine.
    url = unreachable_url()
    gemini_client = GeminiClient(
        "test-key", model="gemini-3.5-flash-lite", timeout=5, fallback_model=BACKUP
    )
    gemini_client._client = genai.Client(
        api_key="test-key", http_options=genai_types.HttpOptions(base_url=url, timeout=5000)
    )
    claude_client = AnthropicClient("test-key", model="claude-opus-5-5", effort="low", timeout=5)
    claude_client._client = anthropic.AsyncAnthropic(
        api_key="test-key", base_url=url, max_retries=0
    )
    for client in (gemini_client, claude_client):
        with pytest.raises(LLMError):
            await client.generate_plan("system", "prompt")
        with pytest.raises(LLMError):
            await client.answer("system", MESSAGES)
        await client.aclose()


# ------------------------------------------------------------------ selection


def settings(**values: Any) -> Settings:
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


def test_auto_prefers_claude_then_gemini_then_rules() -> None:
    both = build_llm_client(settings(anthropic_api_key="a", GEMINI_API_KEY="g"))
    assert isinstance(both, AnthropicClient) and both.model == "claude-opus-5-5"
    assert isinstance(build_llm_client(settings(GEMINI_API_KEY="g")), GeminiClient)
    assert isinstance(build_llm_client(settings(GOOGLE_API_KEY="g")), GeminiClient)
    assert build_llm_client(settings()) is None


def test_gemini_defaults_to_a_fast_model_with_a_backup() -> None:
    default = build_llm_client(settings(GEMINI_API_KEY="g"))
    assert isinstance(default, GeminiClient)
    assert (default.model, default.fallback_model) == ("gemini-3.5-flash-lite", BACKUP)
    chosen = build_llm_client(
        settings(GEMINI_API_KEY="g", gemini_model="gemini-4-hydrogen", gemini_fallback_model="")
    )
    assert isinstance(chosen, GeminiClient)
    assert (chosen.model, chosen.fallback_model) == ("gemini-4-hydrogen", None)


def test_explicit_provider_choice() -> None:
    assert isinstance(
        build_llm_client(
            settings(llm_provider="gemini", anthropic_api_key="a", GEMINI_API_KEY="g")
        ),
        GeminiClient,
    )
    assert build_llm_client(settings(llm_provider="none", anthropic_api_key="a")) is None


def test_missing_or_blank_keys_fall_back_to_rules(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        assert build_llm_client(settings(llm_provider="anthropic", GEMINI_API_KEY="g")) is None
    assert "key is missing" in caplog.text
    assert build_llm_client(settings(anthropic_api_key="   ")) is None


def test_secrets_never_appear_in_settings_repr() -> None:
    configured = settings(anthropic_api_key="sk-ant-secret-value")
    assert "sk-ant-secret-value" not in repr(configured)
    assert "sk-ant-secret-value" not in str(configured.model_dump())
