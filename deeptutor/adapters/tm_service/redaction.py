"""Stateful redaction for content split across tm-service events."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from .errors import REDACTED


class StreamingTokenRedactor:
    """Redact a known token while retaining only possible token prefixes."""

    def __init__(self, token: str) -> None:
        self._token = token
        self._buffer = ""

    def feed(self, text: str) -> str:
        if not self._token:
            return text

        combined = (self._buffer + text).replace(self._token, REDACTED)
        max_tail = min(len(self._token) - 1, len(combined))
        tail_length = 0
        for length in range(max_tail, 0, -1):
            if self._token.startswith(combined[-length:]):
                tail_length = length
                break

        if tail_length:
            self._buffer = combined[-tail_length:]
            return combined[:-tail_length]
        self._buffer = ""
        return combined

    def flush(self) -> str:
        remaining = self._buffer
        self._buffer = ""
        return remaining


__all__ = ["StreamingTokenRedactor"]
