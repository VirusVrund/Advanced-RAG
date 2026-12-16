"""Synchronous Groq completions with optional per-request token accounting."""

import logging
import math
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import TypeVar

from dotenv import load_dotenv
from groq import (
    APIConnectionError,
    APIError,
    APIResponseValidationError,
    APITimeoutError,
    AuthenticationError,
    Groq,
    PermissionDeniedError,
    RateLimitError,
)
from groq.types.chat import ChatCompletion
from groq.types.chat.completion_create_params import ResponseFormat
from pydantic import BaseModel, PydanticInvalidForJsonSchema, ValidationError

load_dotenv(Path(__file__).resolve().parents[2] / ".env")

DEFAULT_MODEL = "openai/gpt-oss-120b"
_Schema = TypeVar("_Schema", bound=BaseModel)
_client_lock = Lock()
_client: Groq | None = None
_model: str | None = None


class LLMError(RuntimeError):
    """An LLM service operation failed."""


class LLMConfigurationError(LLMError):
    """An LLM environment setting is missing or invalid."""


class LLMAuthenticationError(LLMError):
    """Groq rejected the credentials or permissions."""


class LLMRateLimitError(LLMError):
    """Groq rate-limited the request."""


class LLMConnectionError(LLMError):
    """The Groq request timed out or could not connect."""


class LLMResponseError(LLMError):
    """The completion was missing, incomplete, or invalid."""


@dataclass(frozen=True)
class TokenUsage:
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int


def _get_client() -> tuple[Groq, str]:
    global _client, _model
    with _client_lock:
        if _client is not None and _model is not None:
            return _client, _model

        provider = os.getenv("LLM_PROVIDER", "groq").strip().lower()
        model = os.getenv("LLM_MODEL", DEFAULT_MODEL).strip()
        key = os.getenv("GROQ_API_KEY", "").strip()
        if provider != "groq":
            raise LLMConfigurationError("LLM_PROVIDER must be groq.")
        if not model:
            raise LLMConfigurationError("LLM_MODEL must be set.")
        if not key:
            raise LLMConfigurationError("GROQ_API_KEY must be set.")
        try:
            timeout = float(os.getenv("LLM_TIMEOUT_SECONDS", "60"))
            retries = int(os.getenv("LLM_MAX_RETRIES", "2"))
        except ValueError:
            raise LLMConfigurationError("Invalid LLM timeout or retry setting.") from None
        if not math.isfinite(timeout) or timeout <= 0:
            raise LLMConfigurationError("LLM_TIMEOUT_SECONDS must be positive and finite.")
        if retries < 0:
            raise LLMConfigurationError("LLM_MAX_RETRIES must be non-negative.")

        # The SDK's debug request log can include prompt bodies.
        logging.getLogger("groq._base_client").setLevel(logging.WARNING)
        _client = Groq(api_key=key, timeout=timeout, max_retries=retries)
        _model = model
        return _client, _model


def _complete(
    system_message: str,
    user_message: str,
    *,
    temperature: float | None,
    max_completion_tokens: int | None,
    response_format: ResponseFormat | None = None,
) -> ChatCompletion:
    if not all(isinstance(message, str) and message.strip() for message in (system_message, user_message)):
        raise ValueError("System and user messages must be non-empty strings.")
    if temperature is not None and (
        type(temperature) not in (float, int) or not 0 <= temperature <= 2
    ):
        raise ValueError("temperature must be between 0 and 2.")
    if max_completion_tokens is not None and (
        type(max_completion_tokens) is not int or max_completion_tokens < 1
    ):
        raise ValueError("max_completion_tokens must be a positive integer.")

    client, model = _get_client()
    if model == DEFAULT_MODEL and max_completion_tokens is not None and max_completion_tokens > 65536:
        raise ValueError("GPT-OSS 120B supports at most 65536 completion tokens.")
    try:
        return client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": system_message},
                {"role": "user", "content": user_message},
            ],
            temperature=temperature,
            max_completion_tokens=max_completion_tokens,
            response_format=response_format,
        )
    except (AuthenticationError, PermissionDeniedError):
        raise LLMAuthenticationError("Groq rejected the credentials or permissions.") from None
    except RateLimitError:
        raise LLMRateLimitError("Groq rate limit exceeded.") from None
    except APITimeoutError:
        raise LLMConnectionError("Groq request timed out.") from None
    except APIConnectionError:
        raise LLMConnectionError("Could not connect to Groq.") from None
    except APIResponseValidationError:
        raise LLMResponseError("Groq returned an invalid response.") from None
    except APIError:
        raise LLMError("Groq could not complete the request.") from None


def _content(response: ChatCompletion) -> str:
    try:
        choice = response.choices[0]
        content = choice.message.content
        finished = choice.finish_reason == "stop"
    except (IndexError, TypeError, AttributeError):
        raise LLMResponseError("Groq returned an invalid completion.") from None
    if not finished or not isinstance(content, str) or not content.strip():
        raise LLMResponseError("Groq returned an empty or incomplete completion.")
    return content


def _report_usage(
    response: ChatCompletion, on_usage: Callable[[TokenUsage], None] | None,
) -> None:
    usage = response.usage
    if usage is not None and on_usage is not None:
        on_usage(TokenUsage(usage.prompt_tokens, usage.completion_tokens, usage.total_tokens))


def generate_text(
    system_message: str,
    user_message: str,
    *,
    temperature: float | None = None,
    max_completion_tokens: int | None = None,
    on_usage: Callable[[TokenUsage], None] | None = None,
) -> str:
    """Return completion text and optionally deliver token counts to on_usage."""
    response = _complete(
        system_message, user_message,
        temperature=temperature, max_completion_tokens=max_completion_tokens,
    )
    content = _content(response)
    _report_usage(response, on_usage)
    return content


def generate_structured(
    system_message: str,
    user_message: str,
    response_schema: type[_Schema],
    *,
    temperature: float | None = None,
    max_completion_tokens: int | None = None,
    on_usage: Callable[[TokenUsage], None] | None = None,
) -> _Schema:
    """Request a JSON Schema completion and validate it as a Pydantic object."""
    if not isinstance(response_schema, type) or not issubclass(response_schema, BaseModel):
        raise TypeError("response_schema must be a Pydantic model class.")
    try:
        schema = response_schema.model_json_schema()
    except PydanticInvalidForJsonSchema:
        raise ValueError("response_schema must support JSON Schema generation.") from None

    response = _complete(
        system_message, user_message,
        temperature=temperature, max_completion_tokens=max_completion_tokens,
        response_format={
            "type": "json_schema",
            "json_schema": {"name": "response", "strict": False, "schema": schema},
        },
    )
    try:
        result = response_schema.model_validate_json(_content(response), strict=True)
    except ValidationError:
        raise LLMResponseError("Groq response did not match the requested schema.") from None
    _report_usage(response, on_usage)
    return result
