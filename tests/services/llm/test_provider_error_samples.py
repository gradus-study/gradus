"""Replies of real providers, and the kind of failure each one is shown as."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import anthropic
import httpx
import openai
import pytest

from deeptutor.services.i18n import t
from deeptutor.services.llm.error_mapping import map_error
from deeptutor.services.llm.exceptions import (
    LLMAPIError,
    LLMRateLimitError,
    ProviderContentFilteredError,
    ProviderContextWindowError,
    ProviderQuotaExceededError,
)
from deeptutor.services.llm.provider_core.anthropic_provider import AnthropicProvider
from deeptutor.services.llm.provider_core.openai_compat_provider import OpenAICompatProvider
from deeptutor.services.public_errors import error_text


def _as_text(error: Exception) -> str:
    """The failure as the providers hand it on when they do not raise."""
    provider = AnthropicProvider if isinstance(error, anthropic.APIError) else OpenAICompatProvider
    return provider._handle_error(error).content


def _openai(status: int, message: str, type_: str | None = None, code: str | None = None):
    body = {"error": {"message": message, "type": type_, "param": None, "code": code}}
    return _raised(openai.OpenAI(api_key="x"), status, body)


def _gemini(code: int, message: str, status: str):
    body = {"error": {"code": code, "message": message, "status": status}}
    return _raised(openai.OpenAI(api_key="x"), code, body)


def _anthropic(status: int, type_: str, message: str):
    body = {"type": "error", "error": {"type": type_, "message": message}}
    return _raised(anthropic.Anthropic(api_key="x"), status, body)


def _raised(client, status: int, body: dict) -> Exception:
    request = httpx.Request("POST", "http://10.0.0.5/v1/chat/completions")
    return client._make_status_error_from_response(
        httpx.Response(status, json=body, request=request)
    )


_BAD = "invalid_request_error"
_SAMPLES = {
    "openai requests": (
        "rate_limited",
        _openai(
            429, "Rate limit reached for gpt-4o on RPM: Limit 3", "requests", "rate_limit_exceeded"
        ),
    ),
    "openai tokens": (
        "rate_limited",
        _openai(429, "Request too large for gpt-4o on TPM", "tokens", "rate_limit_exceeded"),
    ),
    "openai quota": (
        "quota",
        _openai(429, "You exceeded your current quota", "insufficient_quota", "insufficient_quota"),
    ),
    # The token count holds the digits 429.
    "openai length": (
        "too_long",
        _openai(
            400,
            "This model's maximum context length is 128000 tokens. However, your messages "
            "resulted in 142900 tokens.",
            _BAD,
            "context_length_exceeded",
        ),
    ),
    "openai digits": (
        "other",
        _openai(400, "Invalid value at messages[3]: length 14290 is not a multiple of 4", _BAD),
    ),
    "openai key": ("auth", _openai(401, "Incorrect API key provided", _BAD, "invalid_api_key")),
    "openai model": (
        "not_found",
        _openai(404, "The model `gpt-9` does not exist", _BAD, "model_not_found"),
    ),
    "openai server": (
        "unavailable",
        _openai(500, "The server had an error while processing your request.", "server_error"),
    ),
    "openai policy": (
        "filtered",
        _openai(
            400,
            "Your request was rejected as a result of our safety system.",
            _BAD,
            "content_policy_violation",
        ),
    ),
    "azure filter": (
        "filtered",
        _openai(400, "The response was filtered due to the prompt", None, "content_filter"),
    ),
    "anthropic rate": (
        "rate_limited",
        _anthropic(429, "rate_limit_error", "This request would exceed your rate limit"),
    ),
    "anthropic credit": (
        "quota",
        _anthropic(400, _BAD, "Your credit balance is too low to access the Anthropic API."),
    ),
    "anthropic length": (
        "too_long",
        _anthropic(400, _BAD, "prompt is too long: 214296 tokens > 200000 maximum"),
    ),
    "anthropic size": (
        "too_long",
        _anthropic(413, "request_too_large", "Request exceeds the maximum size"),
    ),
    "anthropic permission": (
        "auth",
        _anthropic(403, "permission_error", "Your API key does not have permission"),
    ),
    "anthropic model": ("not_found", _anthropic(404, "not_found_error", "model: claude-9")),
    "anthropic filter": (
        "filtered",
        _anthropic(400, _BAD, "Output blocked by content filtering policy"),
    ),
    "anthropic busy": ("unavailable", _anthropic(529, "overloaded_error", "Overloaded")),
    "gemini rate": (
        "rate_limited",
        _gemini(
            429,
            "You exceeded your current quota. Quota exceeded for metric: generate_requests",
            "RESOURCE_EXHAUSTED",
        ),
    ),
    "gemini length": (
        "too_long",
        _gemini(
            400,
            "The input token count (1200000) exceeds the maximum number of tokens allowed "
            "(1048576).",
            "INVALID_ARGUMENT",
        ),
    ),
    "gemini key": ("auth", _gemini(400, "API key not valid.", "INVALID_ARGUMENT")),
    "deepseek balance": ("quota", _openai(402, "Insufficient Balance", "unknown_error", _BAD)),
    "deepseek risk": ("filtered", _openai(400, "Content Exists Risk", _BAD, _BAD)),
    "bailian requests": (
        "rate_limited",
        _openai(
            429, "You have exceeded your current request limit.", "limit_requests", "limit_requests"
        ),
    ),
    "bailian tokens a minute": (
        "rate_limited",
        _openai(
            429,
            "Allocated quota exceeded, please increase your quota limit.",
            "insufficient_quota",
            "insufficient_quota",
        ),
    ),
    "bailian burst": (
        "rate_limited",
        _openai(429, "Request rate increased too quickly.", None, "limit_burst_rate"),
    ),
    "bailian arrears": (
        "quota",
        _openai(
            400,
            "Access denied, please make sure your account is in good standing.",
            "Arrearage",
            "Arrearage",
        ),
    ),
    "bailian free tier": (
        "quota",
        _openai(
            403,
            "The free tier of the model has been exhausted.",
            "AllocationQuota.FreeTierOnly",
            "AllocationQuota.FreeTierOnly",
        ),
    ),
    "bailian length": (
        "too_long",
        _openai(
            400,
            "<400> InternalError.Algo.InvalidParameter: Range of input length should be "
            "[1, 129024]",
            _BAD,
            "invalid_parameter_error",
        ),
    ),
    "bailian inspection": (
        "filtered",
        _openai(
            400,
            "<400> InternalError.Algo.DataInspectionFailed: Input data may contain "
            "inappropriate content.",
            "data_inspection_failed",
            "data_inspection_failed",
        ),
    ),
    "relay account": (
        "quota",
        _openai(403, "用户额度不足, 剩余额度: ¥0", "new_api_error", "insufficient_user_quota"),
    ),
    "relay token": ("quota", _openai(403, "令牌额度已用尽", "new_api_error", "")),
    "relay prepaid": (
        "quota",
        _openai(403, "预扣费额度失败", "new_api_error", "pre_consume_token_quota_failed"),
    ),
    "relay key": ("auth", _openai(401, "无效的令牌", "new_api_error", "")),
    "relay busy": (
        "rate_limited",
        _openai(429, "当前分组上游负载已饱和，请稍后再试", "new_api_error", ""),
    ),
    "relay moderation": (
        "filtered",
        _raised(
            openai.OpenAI(api_key="x"),
            403,
            {"error": {"message": "Input flagged by moderation: violence", "code": 403}},
        ),
    ),
    "relay credits": (
        "quota",
        _raised(
            openai.OpenAI(api_key="x"),
            402,
            {"error": {"message": "This request requires more credits", "code": 402}},
        ),
    ),
}


@pytest.mark.parametrize("name", _SAMPLES)
@pytest.mark.parametrize("form", ["raised", "returned as text"])
def test_a_provider_reply_is_shown_as_its_kind(name: str, form: str) -> None:
    kind, error = _SAMPLES[name]
    if form == "returned as text":
        provider = AnthropicProvider if name.startswith("anthropic") else OpenAICompatProvider
        error = map_error(RuntimeError(provider._handle_error(error).content), provider="p")
    shown = error_text(error, language="zh")
    assert shown.split("（编号")[0] == t(f"model.{kind}", language="zh").split("（编号")[0]


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("openai length", ProviderContextWindowError),
        ("bailian length", ProviderContextWindowError),
        ("bailian free tier", ProviderQuotaExceededError),
        ("deepseek risk", ProviderContentFilteredError),
        ("bailian tokens a minute", LLMRateLimitError),
        ("openai digits", LLMAPIError),
    ],
)
def test_callers_get_the_matching_exception(name: str, expected: type[Exception]) -> None:
    error = _SAMPLES[name][1]
    assert type(map_error(error)) is expected
    assert type(map_error(RuntimeError(_as_text(error)))) is expected


@pytest.mark.parametrize("name", [name for name, (kind, _) in _SAMPLES.items() if kind == "quota"])
def test_a_used_up_account_is_not_reported_as_worth_retrying(name: str) -> None:
    """A caller may retry by status code, and waiting does not refill an account."""
    error = _SAMPLES[name][1]
    assert map_error(error).status_code == 402
    assert map_error(RuntimeError(_as_text(error))).status_code == 402


@pytest.mark.parametrize(
    "text",
    ["Error: 429", "429", "[429] slow down", "failed (429)", "code=429", "429 Client Error: x"],
)
def test_a_bare_status_in_its_usual_place_is_a_request_limit(text: str) -> None:
    assert type(map_error(RuntimeError(text))) is LLMRateLimitError


@pytest.mark.parametrize("text", ["messages[429] is empty", "Error: 4290 tokens", "f(429) failed"])
def test_other_uses_of_the_digits_are_not(text: str) -> None:
    assert type(map_error(RuntimeError(text))) is LLMAPIError
