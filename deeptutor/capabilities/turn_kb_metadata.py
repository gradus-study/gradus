# MIT-licensed project file (not derived from DeepTutor sources).
"""Access-checked metadata of the knowledge bases one turn selected.

The knowledge capabilities (Obsidian, subagent, MarginNote, IMA) read it from
synchronous hooks on the event loop, where access checks are refused, so the
turn looks it up in a worker thread first and the answer is kept here. Only an
answer is kept: a check that was too busy to decide yields nothing now (the
library stays unavailable) and is asked again by the turn's next lookup.
"""

from __future__ import annotations

import asyncio
from typing import Any

from deeptutor.core.context import UnifiedContext


def _on_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def selected_kb_metadata(context: UnifiedContext, ref: str) -> dict[str, Any] | None:
    """Metadata of a selected reference, or ``None`` when it may not be used now."""
    from deeptutor.access.knowledge import KB_METADATA_BUSY, resolve_kb_metadata

    known = context.extension("kb_metadata")
    if ref in known:
        return known[ref]
    metadata = resolve_kb_metadata(ref)
    if metadata is KB_METADATA_BUSY:
        return None
    # A refusal on the event loop is about the calling thread, not the library.
    if metadata is not None or not _on_event_loop():
        known[ref] = metadata
    return metadata


__all__ = ["selected_kb_metadata"]
