"""Structured errors for the tm-service adapter boundary.

The orchestrator owns the terminal ERROR/DONE events. This module only defines
the exception carrying the metadata that the orchestrator copies into those
events. Text is bounded and redacted before it reaches the exception.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Iterable

from deeptutor.services.public_errors import LESSON_NOTICE_CODES

_DEFAULT_DETAIL_LIMIT = 400
REDACTED = "[redacted]"
# Teaching puts this before the fixed sentence it wrote for a turn that raised.
_OWN_NOTICE_MARKER = "[管道异常]"


def redact_secrets(value: object, *secrets: str) -> str:
    """Replace known secrets without otherwise rewriting the text.

    Stream content keeps its original whitespace and control characters; only
    the service token is stripped before it can enter a public event.
    """

    text = str(value)
    for secret in secrets:
        if secret:
            text = text.replace(secret, REDACTED)
    return text


def sanitize_text(
    value: object,
    *,
    secrets: Iterable[str] = (),
    limit: int = _DEFAULT_DETAIL_LIMIT,
) -> str:
    """Return bounded, single-line text safe to put in an error or event.

    Only the service token is known to this adapter; every other server-provided
    field is still length-limited. All non-printable characters (including DEL
    and C1 controls) are flattened so a malformed upstream cannot forge log
    lines.
    """

    text = redact_secrets(value, *secrets)
    text = "".join(ch if (ch.isprintable() or ch == "\t") else " " for ch in text)
    text = text.strip()
    if len(text) > limit:
        text = text[: max(0, limit - 3)] + "..."
    return text


class TmServiceError(RuntimeError):
    """A visible tm-service failure with orchestrator-facing metadata.

    ``foreign_detail`` marks a ``detail`` that is not written for the learner,
    such as one taken from a reply; it stays in the log only.
    """

    def __init__(
        self,
        error_code: str,
        detail: str = "",
        *,
        retryable: bool = False,
        partial_response: bool = False,
        secrets: Iterable[str] = (),
        foreign_detail: bool = False,
    ) -> None:
        self.error_code = sanitize_text(error_code, secrets=secrets, limit=80)
        self.retryable = bool(retryable)
        self.partial_response = bool(partial_response)
        safe_detail = sanitize_text(detail, secrets=secrets)
        message = f"tm-service {self.error_code}"
        if safe_detail:
            message = f"{message}: {safe_detail}"
        super().__init__(message)
        self._foreign_detail = foreign_detail
        self._own_notice = safe_detail if self.error_code in LESSON_NOTICE_CODES else ""
        if self.error_code == "pipeline_error" and safe_detail.startswith(_OWN_NOTICE_MARKER):
            self._own_notice = safe_detail.removeprefix(_OWN_NOTICE_MARKER).strip()

    @property
    def public_text(self) -> str:
        """The text for the learner; empty when it could quote another service."""
        if self._own_notice:
            return self._own_notice
        return "" if self._foreign_detail else str(self)

    @property
    def quotes_model_error(self) -> bool:
        """Whether the detail may be what a model call of the lesson failed with."""
        return self._foreign_detail and self.error_code == "pipeline_error"


__all__ = ["REDACTED", "TmServiceError", "redact_secrets", "sanitize_text"]
