# Modified by the Gradus project, 2026.
"""
Error Mapping - Map provider-specific errors to unified exceptions.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import logging
import math
import re

# Import unified exceptions from exceptions.py
from .exceptions import (
    LLMAPIError,
    LLMAuthenticationError,
    LLMError,
    LLMModelNotFoundError,
    LLMRateLimitError,
    LLMTimeoutError,
    ProviderContentFilteredError,
    ProviderContextWindowError,
    ProviderQuotaExceededError,
)

logger = logging.getLogger(__name__)


ErrorClassifier = Callable[[Exception], bool]


@dataclass(frozen=True)
class MappingRule:
    classifier: ErrorClassifier
    factory: Callable[[Exception, str | None], LLMError]


def _instance_of(*types: type[BaseException]) -> ErrorClassifier:
    return lambda exc: isinstance(exc, types)


def _provider_text(exc: Exception) -> str:
    """The message with the provider's error code and type.

    Older OpenAI SDKs print the whole reply in the message; newer ones print only
    its sentence and keep the code and type in ``body``.
    """
    body = getattr(exc, "body", None)
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        body = body["error"]
    fields = body if isinstance(body, dict) else {}
    named = [fields.get("code"), fields.get("type")]
    # A filter names its reason one level down (Azure).
    inner = fields.get("innererror")
    named.append(inner.get("code") if isinstance(inner, dict) else None)
    return " ".join([str(exc), *(value for value in named if isinstance(value, str))])


def _message_contains(*needles: str) -> ErrorClassifier:
    def _classifier(exc: Exception) -> bool:
        msg = _provider_text(exc).lower()
        return any(needle in msg for needle in needles)

    return _classifier


def _class_named(*names: str) -> ErrorClassifier:
    """Match optional SDK exceptions without importing the SDK at startup."""
    expected = set(names)

    def _classifier(exc: Exception) -> bool:
        return any(cls.__name__ in expected for cls in type(exc).__mro__)

    return _classifier


def parse_retry_after_seconds(
    value: object,
    *,
    now: datetime | None = None,
) -> float | None:
    """Parse a numeric or HTTP-date ``Retry-After`` value into seconds."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        seconds = float(value)
    elif isinstance(value, str):
        normalized = value.strip()
        if not normalized:
            return None
        try:
            seconds = float(normalized)
        except ValueError:
            try:
                retry_at = parsedate_to_datetime(normalized)
            except (TypeError, ValueError, OverflowError):
                return None
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=timezone.utc)
            current_time = now or datetime.now(timezone.utc)
            if current_time.tzinfo is None:
                current_time = current_time.replace(tzinfo=timezone.utc)
            return max(0.0, (retry_at - current_time).total_seconds())
    else:
        return None

    if not math.isfinite(seconds) or seconds < 0:
        return None
    return seconds


def retry_after_seconds(
    exc: Exception,
    *,
    now: datetime | None = None,
) -> float | None:
    """Extract a numeric or HTTP-date Retry-After value from an exception."""
    value = getattr(exc, "retry_after", None)
    if value is None:
        response = getattr(exc, "response", None)
        headers = getattr(response, "headers", None)
        get_header = getattr(headers, "get", None)
        if callable(get_header):
            value = get_header("Retry-After")
            if value is None:
                value = get_header("retry-after")

    return parse_retry_after_seconds(value, now=now)


_quota_words = _message_contains(
    "insufficient_quota",
    "insufficient_user_quota",
    "pre_consume_token_quota_failed",
    "allocationquota.freetieronly",
    "arrearage",
    "insufficient balance",
    "insufficient_balance",
    "insufficient credit",
    "credit balance is too low",
    "requires more credits",
    "余额不足",
    "额度不足",
    "额度已用尽",
    "欠费",
)
# Bailian's limit per minute, sent with the code of a used-up quota.
_minute_quota = _message_contains("allocated quota exceeded")


def _quota_spent(exc: Exception) -> bool:
    """Waiting does not refill an account, so this is told apart from a request limit."""
    return _quota_words(exc) and not _minute_quota(exc)


def names_used_up_quota(text: str) -> bool:
    return _quota_spent(RuntimeError(text))


def _rate_limit_error(exc: Exception, provider: str | None) -> LLMRateLimitError:
    """Map rate-limit errors without discarding their server retry hint."""
    spent = _quota_spent(exc)
    error_type = ProviderQuotaExceededError if spent else LLMRateLimitError
    error = error_type(
        str(exc),
        retry_after=retry_after_seconds(exc),
        provider=provider,
    )
    if spent:
        # Callers retry by status code; 429 would say that waiting helps.
        error.status_code = 402
    return error


_names_rate_limit = _message_contains(
    "rate limit",
    "rate_limit",
    "quota",
    "limit_requests",
    "limit_burst_rate",
    "负载已饱和",
)


# How a status stands alone in a text, unlike an index or a count.
_BARE_429 = re.compile(
    r"^\s*(?:error(?: calling llm)?:\s*)?429\b|(?<!\w)(?:\[429\]|\(429\))"
    r"|\bcode\s*=\s*429\b|\b429 client error\b",
    re.IGNORECASE,
)


def _mentions_rate_limit(exc: Exception) -> bool:
    # Imported here because the providers import this package.
    from .provider_core.base import LLMProvider

    text = str(exc)
    # Bare digits also occur in token counts and request IDs.
    return (
        _names_rate_limit(exc)
        or LLMProvider._status_code_from_message(text) == 429
        or bool(_BARE_429.search(text))
    )


_GLOBAL_RULES: list[MappingRule] = [
    MappingRule(
        classifier=_instance_of(asyncio.TimeoutError, TimeoutError),
        factory=lambda exc, provider: LLMTimeoutError(
            str(exc) or "Request timed out", provider=provider
        ),
    ),
    MappingRule(
        classifier=_class_named("AuthenticationError", "AuthenticationStatusError"),
        factory=lambda exc, provider: LLMAuthenticationError(str(exc), provider=provider),
    ),
    MappingRule(
        classifier=_class_named("RateLimitError"),
        factory=_rate_limit_error,
    ),
    # Before the limits, whose words these texts can also contain.
    MappingRule(
        classifier=_message_contains(
            "context length",
            "maximum context",
            "context_length_exceeded",
            "prompt is too long",
            "request_too_large",
            "input token count",
            "range of input length should be",
        ),
        factory=lambda exc, provider: ProviderContextWindowError(str(exc), provider=provider),
    ),
    MappingRule(
        classifier=_message_contains(
            "content_filter",
            "content_policy_violation",
            "content filtering policy",
            "data_inspection_failed",
            "datainspectionfailed",
            "content exists risk",
            "flagged by moderation",
        ),
        factory=lambda exc, provider: ProviderContentFilteredError(
            str(exc), status_code=getattr(exc, "status_code", None), provider=provider
        ),
    ),
    MappingRule(
        classifier=lambda exc: _quota_spent(exc) or _mentions_rate_limit(exc),
        factory=_rate_limit_error,
    ),
    # Providers that return a failure as text leave no status code to read.
    MappingRule(
        classifier=_message_contains(
            "invalid_api_key",
            "incorrect api key",
            "invalid api key",
            "api key not valid",
            "authentication_error",
            "permission_error",
            "无效的令牌",
        ),
        factory=lambda exc, provider: LLMAuthenticationError(str(exc), provider=provider),
    ),
    MappingRule(
        classifier=_message_contains("model_not_found", "model not found", "not_found_error"),
        factory=lambda exc, provider: LLMModelNotFoundError(str(exc), provider=provider),
    ),
]


def map_error(exc: Exception, provider: str | None = None) -> LLMError:
    """Map provider-specific errors to unified internal exceptions.

    An exception that is already an ``LLMError`` is returned *itself*, not a
    replacement: re-running the rules would re-classify a precise error into a
    vaguer one (an ``LLMTimeoutError`` fell out as a bare ``LLMAPIError``), and
    callers such as the LightRAG adapter re-raise the terminal error and
    compare identity. Filling in ``provider`` when the raiser did not know it is
    therefore an in-place write on the caller's exception — deliberate, and the
    only field this function mutates.
    """
    if isinstance(exc, LLMError):
        if exc.provider is None:
            exc.provider = provider
        return exc

    # Heuristic check for status codes before rules
    status_code = getattr(exc, "status_code", None)
    if status_code == 401:
        return LLMAuthenticationError(str(exc), provider=provider)
    if status_code == 429:
        return _rate_limit_error(exc, provider)

    for rule in _GLOBAL_RULES:
        if rule.classifier(exc):
            return rule.factory(exc, provider)

    return LLMAPIError(str(exc), status_code=status_code, provider=provider)
