"""Tell a person that something broke without repeating the exception's text.

That text can name internal addresses, file paths or a provider's reply. A text
this program wrote for the reader is shown as it is. A model or network failure
becomes the fixed sentence for its kind, and everything else a sentence with a
short reference, so callers must log the cause next to the text they show.

An exception class declares its text safe with ``public_text``.
"""

from __future__ import annotations

from contextlib import suppress
from functools import lru_cache
import logging
from pathlib import PurePath
import re
import secrets
import traceback
from typing import TYPE_CHECKING, Any

from deeptutor.logging.redaction import redact_text, redact_urls
from deeptutor.services.i18n import messages, t

if TYPE_CHECKING:
    from deeptutor.core.tool_protocol import ToolResult

logger = logging.getLogger(__name__)

# SDKs whose errors come from a model call. Other HTTP clients also serve
# other features, so their status errors say nothing about the model.
_MODEL_SDKS = frozenset({"openai", "anthropic"})
_STATUS_KINDS = {
    401: "auth",
    402: "quota",
    403: "auth",
    404: "not_found",
    408: "timeout",
    413: "too_long",
    429: "rate_limited",
    504: "timeout",
}
# Failures whose stored text this program always wrote itself.
_OWN_FAILURE_CODES = frozenset(
    {
        "attachment_size_exceeded",
        "capability_incomplete",
        "handoff_failed",
        "reasoning_budget_exhausted",
        "server_shutdown",
        "worker_lost",
    }
)
# Codes tm-service sends with a sentence it wrote for the learner.
LESSON_NOTICE_CODES = frozenset(
    {
        "planning_failed",
        "turn_failed",
        "empty_message",
        "empty_body",
        "writer_unavailable:timeout",
        "writer_unavailable:quota",
        "writer_unavailable:upstream",
    }
)
_TM_FAILURE = re.compile(r"tm-service (?P<code>[a-z_:]+?)(?:: (?P<detail>.*))?", re.DOTALL)
# Failures of the call itself, each with its sentence for the learner.
_TM_CALL_KEYS = {
    "tm_service_config": "lesson.not_configured",
    "tm_service_empty_response": "lesson.empty",
    "tm_service_protocol": "lesson.interrupted",
    "tm_service_timeout": "lesson.timeout",
    "tm_service_transport": "lesson.unreachable",
}
# The same for a refusal that names nothing but its HTTP status.
_TM_STATUS_KEYS = {
    "tm_service_auth": "lesson.not_configured",
    "tm_service_rejected": "lesson.interrupted",
    "tm_service_unavailable": "lesson.unreachable",
}


def new_reference() -> str:
    return secrets.token_hex(4)


def public_message(reference: str, *, language: str | None = None) -> str:
    return t("api.internal_error", language=language, reference=reference)


def _reference_for(exc: BaseException) -> str:
    """One reference per failure, since several layers may each report it."""
    reference = getattr(exc, "public_reference", None)
    if not isinstance(reference, str):
        reference = new_reference()
        with suppress(AttributeError):
            exc.public_reference = reference  # type: ignore[attr-defined]
    return reference


def error_text(exc: BaseException, *, language: str | None = None) -> str:
    """The text to show for ``exc``."""
    from deeptutor.services.model_selection.granted import LLMNotGranted

    if isinstance(exc, LLMNotGranted):
        return t("model.no_model", language=language)
    own = _own_text(exc)
    if own:
        lesson = _TM_FAILURE.fullmatch(own)
        key = _lesson_key(lesson) if lesson else ""
        return t(key, language=language) if key else own
    kind = _model_error_kind(exc)
    if kind == "other":
        return t("model.other", language=language, reference=_reference_for(exc))
    if kind == "connection":
        return t("api.connection_failed", language=language, reference=_reference_for(exc))
    if kind:
        return t(f"model.{kind}", language=language)
    return public_message(_reference_for(exc), language=language)


def _lesson_key(lesson: re.Match[str]) -> str:
    """The sentence for a failed call to the lesson service, if it was the call."""
    code, detail = lesson["code"], lesson["detail"] or ""
    if code in _TM_STATUS_KEYS and re.fullmatch(r"HTTP \d{3}", detail):
        return _TM_STATUS_KEYS[code]
    return _TM_CALL_KEYS.get(code, "")


def failure_site(exc: BaseException) -> str:
    """The type of ``exc`` and where it was raised, for a log that must not quote it."""
    frames = traceback.extract_tb(exc.__traceback__)[-6:]
    places = " > ".join(f"{PurePath(frame.filename).name}:{frame.lineno}" for frame in frames)
    return f"{type(exc).__name__} at {places}" if places else type(exc).__name__


def model_cause(exc: BaseException) -> str:
    """The reason of ``exc`` for the model, without credentials."""
    return redact_text(redact_urls(str(exc))) or type(exc).__name__


def failed_tool_result(
    exc: BaseException,
    key: str = "",
    *,
    tool: str,
    content: str = "",
    metadata: dict[str, Any] | None = None,
    **params: object,
) -> ToolResult:
    """The result of a tool that caught ``exc`` itself.

    The model gets ``content``, or the cause, to pick another way. The learner
    gets the sentence ``key``, or the general one, in the live event as well as
    in the stored one. ``metadata`` goes to both, so it must not quote ``exc``.
    """
    # Tools are imported while the services package still loads.
    from deeptutor.core.tool_protocol import ToolResult

    reference = _reference_for(exc)
    shown = t(key or "tool.failed", tool=tool, reference=reference, **params)
    logger.warning("Tool %s failed: %s (reference %s)", tool, failure_site(exc), reference)
    return ToolResult(
        content=redact_text(content) or f"{tool} failed: {type(exc).__name__}: {model_cause(exc)}",
        success=False,
        metadata=dict(metadata or {}),
        public_result={"content": shown, "metadata": dict(metadata or {})},
    )


def stored_error_text(
    text: str, code: str = "", *, language: str | None = None, unknown: str = "turn.failed"
) -> str:
    """The text to show for the ``error`` a failed turn was saved with.

    Older versions saved the exception's own text. Whatever cannot be told to
    be written by this program is replaced, at the cost of some notices.
    """
    text = text.strip()
    if not text or code in _OWN_FAILURE_CODES or _written_here(text, code):
        return text
    lesson = _TM_FAILURE.fullmatch(text)
    if lesson and lesson["code"] in LESSON_NOTICE_CODES and lesson["detail"]:
        return lesson["detail"]
    if lesson and (key := _lesson_key(lesson)):
        return t(key, language=language)
    if code == "provider_transport":
        return t("model.unavailable", language=language)
    # A full disk also speaks of a quota, and tm-service refuses with a status of its own.
    unrelated = "[Errno" in text or text.startswith("tm-service tm_service_")
    kind = "" if unrelated else _provider_error_kind(RuntimeError(text))
    if kind in {"", "unavailable"}:
        return t(unknown, language=language)
    return t(f"model.{kind}", language=language)


def _written_here(text: str, code: str) -> bool:
    if _TM_FAILURE.fullmatch(text):
        return False
    # Older versions put "tm-service" before the text of these.
    return code in LESSON_NOTICE_CODES | {"pipeline_error"} or bool(
        _own_sentences().fullmatch(text)
    )


@lru_cache(maxsize=1)
def _own_sentences() -> re.Pattern[str]:
    from deeptutor.services.model_selection.granted import LLMNotGranted

    sentences = [
        template
        for key, template in messages()
        if key.startswith(("lesson.", "model.", "turn."))
        or key in {"api.internal_error", "api.connection_failed"}
    ]
    sentences += ["Turn cancelled", "Server shutdown interrupted this turn", str(LLMNotGranted())]
    return re.compile(
        "|".join(
            re.escape(text).replace(re.escape("{reference}"), "[0-9a-f]{8}") for text in sentences
        )
    )


def _own_text(exc: BaseException) -> str:
    from deeptutor.services.session.workspace_models import WorkspaceError

    if isinstance(exc, WorkspaceError):
        return str(exc)
    own = getattr(exc, "public_text", None)
    return own if isinstance(own, str) else ""


def _model_error_kind(exc: BaseException) -> str:
    """Name the failed model call behind ``exc``; empty when there is none.

    Wrappers are read together with their cause: a refused request arrives here
    as a connection failure once the retries are spent. ``connection`` is a
    network failure that nothing ties to a model.
    """
    from deeptutor.services.llm.exceptions import LLMError, LLMProviderTransportError
    from deeptutor.services.llm.request_compat import is_transient_transport_error

    fallback = neutral = ""
    current: BaseException | None = exc
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, Exception):
            is_model = (
                isinstance(current, LLMError)
                or type(current).__module__.split(".", 1)[0] in _MODEL_SDKS
            )
            quoted = getattr(current, "quotes_model_error", False)
            if (is_model or quoted) and (kind := _provider_error_kind(current)):
                # A lesson talks to more services than the model.
                return "connection" if quoted and kind == "unavailable" else kind
            if not is_model and is_transient_transport_error(current):
                if _is_timeout(current):
                    neutral = "timeout"
                neutral = neutral or "connection"
            elif not fallback:
                if isinstance(current, LLMProviderTransportError):
                    fallback = "interrupted" if current.partial_response else "unavailable"
                elif is_transient_transport_error(current):
                    fallback = "timeout" if _is_timeout(current) else "unavailable"
                elif is_model:
                    fallback = "other"
        current = current.__cause__
    return fallback or neutral


def _is_timeout(exc: Exception) -> bool:
    return any("Timeout" in cls.__name__ for cls in type(exc).__mro__)


def _provider_error_kind(exc: Exception) -> str:
    from deeptutor.services.llm.error_mapping import map_error
    from deeptutor.services.llm.exceptions import (
        LLMAuthenticationError,
        LLMCircuitBreakerError,
        LLMConfigError,
        LLMModelNotFoundError,
        LLMRateLimitError,
        LLMTimeoutError,
        ProviderContentFilteredError,
        ProviderContextWindowError,
        ProviderQuotaExceededError,
    )
    from deeptutor.services.llm.provider_core.base import LLMProvider

    kinds = (
        (LLMConfigError, "not_configured"),
        (LLMAuthenticationError, "auth"),
        (ProviderQuotaExceededError, "quota"),
        (LLMRateLimitError, "rate_limited"),
        (LLMTimeoutError, "timeout"),
        (LLMModelNotFoundError, "not_found"),
        (ProviderContextWindowError, "too_long"),
        (ProviderContentFilteredError, "filtered"),
        (LLMCircuitBreakerError, "unavailable"),
    )
    # Most providers return the failure as text, which only the second reading sees.
    for mapped in (map_error(exc), map_error(RuntimeError(str(exc)))):
        for error_type, kind in kinds:
            if isinstance(mapped, error_type):
                return kind
    text = str(exc).lower()
    status = getattr(exc, "status_code", None) or LLMProvider._status_code_from_message(text)
    if isinstance(status, int):
        return _STATUS_KINDS.get(status, "unavailable" if status >= 500 else "")
    if any(marker in text for marker in ("timeout", "timed out", "stalled")):
        return "timeout"
    if "server_error" in text or LLMProvider._is_transient_error(text):
        return "unavailable"
    return ""
