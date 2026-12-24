# Modified by the Gradus project, 2026.
"""Public re-exports for backend-owned, adapter-neutral turn contracts."""

from deeptutor.core.turn_request import (
    BookReference,
    LLMSelection,
    MemoryReference,
    NewAttachment,
    QuotedPassage,
    SentAttachment,
    TurnAttachment,
    TurnRequest,
)

__all__ = [
    "BookReference",
    "LLMSelection",
    "MemoryReference",
    "NewAttachment",
    "QuotedPassage",
    "SentAttachment",
    "TurnAttachment",
    "TurnRequest",
]
