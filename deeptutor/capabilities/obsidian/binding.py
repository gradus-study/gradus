# Modified by the Gradus project, 2026.
"""Resolve which connected Obsidian vault (if any) the current turn targets.

The binding is derived once per turn from the user's selected knowledge bases:
the first selection whose KB metadata is ``type == obsidian`` wins, and its
``vault_path`` becomes the live vault the Obsidian tools operate on. The
metadata is kept for the turn (``turn_kb_metadata``) so ``is_active`` /
``augment_kwargs`` / ``system_block`` share a single lookup. Pure read — no audit
side-effects (unlike ``resolve_for_rag``), and access errors resolve to "no
vault" rather than raising.
"""

from __future__ import annotations

from deeptutor.capabilities.turn_kb_metadata import selected_kb_metadata
from deeptutor.core.context import UnifiedContext
from deeptutor.knowledge.kb_types import OBSIDIAN_KB_TYPE


def vault_for_turn(context: UnifiedContext) -> dict[str, str] | None:
    """Return ``{"ref", "name", "path"}`` of the selected Obsidian vault, or ``None``."""
    return _resolve(context)


def _resolve(context: UnifiedContext) -> dict[str, str] | None:
    for ref in context.knowledge_bases or []:
        ref = str(ref).strip()
        if not ref:
            continue
        meta = selected_kb_metadata(context, ref)
        if not meta or meta.get("type") != OBSIDIAN_KB_TYPE:
            continue
        path = str(meta.get("vault_path") or "").strip()
        if path:
            return {"ref": ref, "name": str(meta.get("name") or ref), "path": path}
    return None


def obsidian_vault_refs(context: UnifiedContext) -> set[str]:
    """Return every selected KB ref that resolves to a connected Obsidian vault.

    The capability only *operates* on the first vault (see :func:`vault_for_turn`),
    but all vault refs are reported here so the chat pipeline can exclude them
    from the ``rag`` surface — ``rag`` has no index for a live vault (issue #650).
    """
    refs: set[str] = set()
    for ref in context.knowledge_bases or []:
        ref = str(ref).strip()
        if not ref:
            continue
        meta = selected_kb_metadata(context, ref)
        if (
            meta
            and meta.get("type") == OBSIDIAN_KB_TYPE
            and str(meta.get("vault_path") or "").strip()
        ):
            refs.add(ref)
    return refs


__all__ = ["obsidian_vault_refs", "vault_for_turn"]
