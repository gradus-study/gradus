# Modified by the Gradus project, 2026.
"""Resolve which connected MarginNote 4 library (if any) the current turn targets.

Mirrors the Obsidian binding pattern: the first selected KB whose metadata is
``type == marginnote4`` wins. The store derived from its reference
becomes the live store the MarginNote tools query. The metadata is kept for
the turn (``turn_kb_metadata``) so ``is_active`` / ``augment_kwargs`` / ``system_block``
share a single resolution.
"""

from __future__ import annotations

from deeptutor.capabilities.turn_kb_metadata import selected_kb_metadata
from deeptutor.core.context import UnifiedContext
from deeptutor.knowledge.kb_types import MARGINNOTE4_KB_TYPE


def marginnote_binding(context: UnifiedContext) -> dict[str, str] | None:
    """Return ``{"name", "db_path"}`` of the selected MN4 KB, or ``None``."""
    return _resolve(context)


def _resolve(context: UnifiedContext) -> dict[str, str] | None:
    for ref in context.knowledge_bases or []:
        ref = str(ref).strip()
        if not ref:
            continue
        meta = selected_kb_metadata(context, ref)
        if not meta or meta.get("type") != MARGINNOTE4_KB_TYPE:
            continue
        from deeptutor.capabilities.marginnote4.store import resolve_db_path

        db_path = str(resolve_db_path(ref))
        return {"name": str(meta.get("name") or ref), "db_path": db_path}
    return None


def marginnote_kb_refs(context: UnifiedContext) -> set[str]:
    """Return every selected KB ref that resolves to a connected MN4 library.

    All MN4 refs are reported so the chat pipeline can exclude them from the
    ``rag`` surface, exactly like Obsidian vault refs.
    """
    refs: set[str] = set()
    for ref in context.knowledge_bases or []:
        ref = str(ref).strip()
        if not ref:
            continue
        meta = selected_kb_metadata(context, ref)
        if meta and meta.get("type") == MARGINNOTE4_KB_TYPE:
            refs.add(ref)
    return refs


__all__ = ["marginnote_binding", "marginnote_kb_refs"]
