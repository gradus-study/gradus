# Modified by the Gradus project, 2026.
"""Distinguish managed libraries from external pointers.

Managed libraries have no type discriminator. The supported external kind is
``linked``, a read-only pointer to a pre-built core index. Unknown typed records
are not managed libraries: they must never grant access to a same-named local
folder or allow its deletion.
"""

from __future__ import annotations

from typing import Any

LINKED_KB_TYPE = "linked"
LEGACY_EXTERNAL_FIELDS = frozenset({"external_path", "vault_path"})


def is_connected_kb(entry: Any) -> bool:
    """Return whether an entry is outside the managed-library lifecycle.

    Only untyped records own local files. An unknown discriminator must not
    turn a persisted external pointer into a same-named managed directory.
    """
    return isinstance(entry, dict) and (
        bool(entry.get("type")) or any(field in entry for field in LEGACY_EXTERNAL_FIELDS)
    )


def is_default_shared_library(entry: Any) -> bool:
    entry = entry or {}
    return not is_connected_kb(entry) and entry.get("visible_to_students", True) is not False


def supports_local_raw_files(entry: Any) -> bool:
    """Only untyped libraries own a DeepTutor-managed raw directory."""
    return isinstance(entry, dict) and not is_connected_kb(entry)


def external_root_of(entry: Any) -> str | None:
    """Return the supported linked index's external root, never an unknown kind's."""
    if not isinstance(entry, dict) or entry.get("type") != LINKED_KB_TYPE:
        return None
    return entry.get("external_path")


__all__ = [
    "LINKED_KB_TYPE",
    "is_connected_kb",
    "is_default_shared_library",
    "supports_local_raw_files",
    "external_root_of",
]
