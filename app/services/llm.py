"""GenAI providers behind one small interface: Claude (Anthropic) and Gemini (Google).

``build_llm_client`` picks the provider from configuration - an explicit ``LLM_PROVIDER``, or in
``auto`` mode whichever API key is present (Claude first). With no key the app still works on its
deterministic rules engine, so a missing or failing provider never breaks the experience.
"""

from __future__ import annotations

import logging
from typing import Literal, Protocol, TypedDict

import anthropic
import httpx
import httpx2
from anthropic.types.beta import BetaAssistantMessageParam, BetaUserMessageParam
from google import genai
from google.genai import errors as genai_errors
from google.genai import types as genai_types
from pydantic import ValidationError

from app.config import Effort, Settings
from app.schemas import LLMPlan

logger = logging.getLogger(__name__)

# Server-side fallbacks: if Claude's safety classifiers decline a (benign) request, the API re-runs
# it on Anthropic's recommended fallback model within the same call instead of failing.
CLAUDE_BETAS = ["server-side-fallback-2026-07-01"]
PLAN_MAX_TOKENS = 16_000
ANSWER_MAX_TOKENS = 4_000
BACKUP_TIMEOUT_SECONDS = 25.0  # upper limit for the Gemini backup model's single attempt

# google-genai doesn't wrap transport failures (refused connections, timeouts) in its own error
# type, and it sends through httpx2 or httpx depending on what is installed: catch all three so
# an unreachable Gemini falls back to the rules engine instead of failing the request.
_GEMINI_ERRORS = (genai_errors.APIError, httpx.HTTPError, httpx2.HTTPError)


class LLMError(RuntimeError):
    """The provider failed, refused, or returned unusable output."""


class ChatMessage(TypedDict):
    role: Literal["user", "assistant"]
    content: str


class LLMClient(Protocol):
    provider: str
    model: str

    async def generate_plan(self, system: str, prompt: str) -> LLMPlan: ...

    async def answer(self, system: str, messages: list[ChatMessage]) -> str: ...

    async def aclose(self) -> None: ...


def _describe(exc: Exception) -> str:
    status = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    return f"{type(exc).__name__}" + (f" (HTTP {status})" if status else "")


def _claude_messages(
    messages: list[ChatMessage],
) -> list[BetaUserMessageParam | BetaAssistantMessageParam]:
    converted: list[BetaUserMessageParam | BetaAssistantMessageParam] = []
    for message in messages:
        if message["role"] == "user":
            converted.append(BetaUserMessageParam(role="user", content=message["content"]))
        else:
            converted.append(
                BetaAssistantMessageParam(role="assistant", content=message["content"])
            )
    return converted


class AnthropicClient:
    """Claude via the official SDK: typed structured output for plans, text for Q&A."""

    provider = "anthropic"

    def __init__(self, api_key: str, *, model: str, effort: Effort, timeout: float) -> None:
        self.model = model
        self._effort: Effort = effort
        self._client = anthropic.AsyncAnthropic(api_key=api_key, timeout=timeout, max_retries=1)

    async def generate_plan(self, system: str, prompt: str) -> LLMPlan:
        try:
            response = await self._client.beta.messages.parse(
                model=self.model,
                max_tokens=PLAN_MAX_TOKENS,
                system=system,
                messages=[{"role": "user", "content": prompt}],
                output_format=LLMPlan,
                output_config={"effort": self._effort},
                betas=CLAUDE_BETAS,
                fallbacks="default",
            )
        except (anthropic.APIError, ValidationError) as exc:
            raise LLMError(f"Claude plan request failed: {_describe(exc)}") from exc
        if response.stop_reason == "refusal" or response.parsed_output is None:
            raise LLMError(f"Claude returned no plan (stop_reason={response.stop_reason})")
        return response.parsed_output

    async def answer(self, system: str, messages: list[ChatMessage]) -> str:
        try:
            response = await self._client.beta.messages.create(
                model=self.model,
                max_tokens=ANSWER_MAX_TOKENS,
                system=system,
                messages=_claude_messages(messages),
                output_config={"effort": self._effort},
                betas=CLAUDE_BETAS,
                fallbacks="default",
            )
        except anthropic.APIError as exc:
            raise LLMError(f"Claude answer request failed: {_describe(exc)}") from exc
        text = "".join(block.text for block in response.content if block.type == "text").strip()
        if response.stop_reason == "refusal" or not text:
            raise LLMError(f"Claude returned no answer (stop_reason={response.stop_reason})")
        return text

    async def aclose(self) -> None:
        await self._client.close()


class GeminiClient:
    """Gemini via the google-genai SDK, using a response schema for plans.

    Popular Gemini models are sometimes overloaded (HTTP 503), out of free-tier quota (429) or
    retired (404). When the main model fails, the request is retried once on a backup model
    before the planner falls back to the rules engine.
    """

    provider = "gemini"

    def __init__(
        self, api_key: str, *, model: str, timeout: float, fallback_model: str | None = None
    ) -> None:
        self.model = model
        backup = (fallback_model or "").strip()
        self.fallback_model = backup if backup and backup != model else None
        # A shorter limit for the backup keeps a slow main attempt plus the backup inside the
        # browser's 90-second limit for AI requests (GENAI_TIMEOUT_MS in static/js/api.js).
        self._backup_http_options = genai_types.HttpOptions(
            timeout=int(min(timeout, BACKUP_TIMEOUT_SECONDS) * 1000)
        )
        self._client = genai.Client(
            api_key=api_key, http_options=genai_types.HttpOptions(timeout=int(timeout * 1000))
        )

    async def _generate(
        self, contents: str | list[genai_types.Content], config: genai_types.GenerateContentConfig
    ) -> genai_types.GenerateContentResponse:
        """Ask the main model, then the backup model once if the main one fails."""
        attempts = [(self.model, config)]
        if self.fallback_model:
            backup_config = config.model_copy(update={"http_options": self._backup_http_options})
            attempts.append((self.fallback_model, backup_config))
        failures: list[str] = []
        last_error: Exception | None = None
        for model, model_config in attempts:
            try:
                return await self._client.aio.models.generate_content(
                    model=model, contents=contents, config=model_config
                )
            except _GEMINI_ERRORS as exc:
                failures.append(f"{model}: {_describe(exc)}")
                last_error = exc
                if len(failures) < len(attempts):
                    logger.warning(
                        "Gemini model %s failed (%s); trying backup model %s",
                        model,
                        _describe(exc),
                        attempts[len(failures)][0],
                    )
        raise LLMError(f"Gemini request failed ({'; '.join(failures)})") from last_error

    async def generate_plan(self, system: str, prompt: str) -> LLMPlan:
        config = genai_types.GenerateContentConfig(
            system_instruction=system,
            response_mime_type="application/json",
            response_schema=LLMPlan,
            temperature=0.4,
            max_output_tokens=PLAN_MAX_TOKENS,
        )
        response = await self._generate(prompt, config)
        if isinstance(response.parsed, LLMPlan):
            return response.parsed
        try:
            return LLMPlan.model_validate_json(response.text or "")
        except ValidationError as exc:
            raise LLMError("Gemini returned an invalid plan") from exc

    async def answer(self, system: str, messages: list[ChatMessage]) -> str:
        contents = [
            genai_types.Content(
                role="user" if m["role"] == "user" else "model",
                parts=[genai_types.Part.from_text(text=m["content"])],
            )
            for m in messages
        ]
        config = genai_types.GenerateContentConfig(
            system_instruction=system, temperature=0.5, max_output_tokens=ANSWER_MAX_TOKENS
        )
        response = await self._generate(contents, config)
        text = (response.text or "").strip()
        if not text:
            raise LLMError("Gemini returned an empty answer")
        return text

    async def aclose(self) -> None:
        await self._client.aio.aclose()


def _secret(value: object) -> str | None:
    getter = getattr(value, "get_secret_value", None)
    secret = getter().strip() if callable(getter) else ""
    return secret or None


def build_llm_client(settings: Settings) -> LLMClient | None:
    """The configured provider, or ``None`` to run on the rules engine alone."""
    choice = settings.llm_provider
    anthropic_key = _secret(settings.anthropic_api_key)
    gemini_key = _secret(settings.gemini_api_key)
    timeout = settings.llm_timeout_seconds

    if choice in ("auto", "anthropic") and anthropic_key:
        logger.info("GenAI provider: Claude (%s)", settings.anthropic_model)
        return AnthropicClient(
            anthropic_key,
            model=settings.anthropic_model,
            effort=settings.anthropic_effort,
            timeout=timeout,
        )
    if choice in ("auto", "gemini") and gemini_key:
        client = GeminiClient(
            gemini_key,
            model=settings.gemini_model,
            timeout=timeout,
            fallback_model=settings.gemini_fallback_model,
        )
        logger.info(
            "GenAI provider: Gemini (%s, backup: %s)",
            client.model,
            client.fallback_model or "none",
        )
        return client
    if choice not in ("auto", "none"):
        logger.warning("LLM_PROVIDER=%s but its API key is missing; using rules only", choice)
    else:
        logger.info("No GenAI API key configured; using the deterministic rules engine")
    return None
