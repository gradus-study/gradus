"""Errors shared between the library search pipeline and its backend callers."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from typing import Any


class NeedsReindexError(RuntimeError):
    """A published index cannot be written until the KB is rebuilt."""

    error_type = "fts_schema_mismatch"
    needs_reindex = True

    def __init__(self, message: str) -> None:
        self.message = str(message)
        super().__init__(self.message)

    def to_detail(self) -> dict[str, Any]:
        return {
            "error_type": self.error_type,
            "needs_reindex": self.needs_reindex,
            "message": self.message,
        }


__all__ = ["NeedsReindexError"]
