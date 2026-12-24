# MIT-licensed project file (not derived from DeepTutor sources).
"""Conversion-only transport types and error scrubbing, independent of the engine chain."""

from dataclasses import dataclass
import re


@dataclass(frozen=True)
class CloudResult:
    status: str
    pages: list[tuple[int, dict, dict]] | None
    error: str | None


_SCRUB = re.compile(
    r"(?i)(bearer\s+)\S+|\b(sk|pk|ak|tok|key)[-_][A-Za-z0-9_\-]{8,}|\b[A-Za-z0-9_\-]{32,}\b"
)


def scrub(text: str) -> str:
    """Remove token-looking strings from a log line."""
    return _SCRUB.sub(lambda m: (m.group(1) or "") + "***", text)


class CloudError:
    """Short, secret-free text for a cloud failure."""

    MAX_CHARS = 200
    _QUERY = re.compile(r"\?[^\s'\"<>]*")
    _ASSIGNED = re.compile(
        r"(?i)\b(access[_-]?token|refresh[_-]?token|api[_-]?key|token|secret|password|passwd|"
        r"authorization|credential|signature|sig|key)\b(\s*[=:]\s*)([^\s,;&]+)"
    )
    _WORD_VALUE = re.compile(
        r"(?i)\b(access[_-]?token|refresh[_-]?token|api[_-]?key|token|secret|password|passwd|"
        r"authorization|credential|signature|sig|key)\b(\s+)([^\s,;&]+)"
    )
    _TOKEN_WORD = re.compile(
        r"(?i)\b(?=[A-Za-z0-9_-]{8,}\b)[A-Za-z0-9_-]*"
        r"(?:token|secret|password|passwd|apikey|api_key|credential|signature)"
        r"[A-Za-z0-9_-]*\b"
    )

    @staticmethod
    def sanitize(text: str, *, max_chars: int = MAX_CHARS) -> str:
        value = CloudError._QUERY.sub("", str(text))
        value = scrub(value)
        value = CloudError._ASSIGNED.sub(r"\1\2***", value)
        value = CloudError._WORD_VALUE.sub(r"\1\2***", value)
        value = CloudError._TOKEN_WORD.sub("***", value)
        value = " ".join(value.split())
        if len(value) > max_chars:
            value = value[: max(0, max_chars - 3)] + "..."
        return value

    @staticmethod
    def describe(exc: BaseException, *, max_chars: int = MAX_CHARS) -> str:
        """Return the exception type and a bounded sanitized message."""
        message = CloudError.sanitize(str(exc), max_chars=max_chars)
        detail = f"{type(exc).__name__}: {message}" if message else type(exc).__name__
        return CloudError.sanitize(detail, max_chars=max_chars)
