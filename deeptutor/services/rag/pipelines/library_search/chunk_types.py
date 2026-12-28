"""Stable chunk identities used by library_search candidates."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Mapping
import hashlib
from typing import Any


class ChunkIdentity:
    """Derive the public content identity used by candidates and the cache."""

    @staticmethod
    def of(candidate: Mapping[str, Any]) -> tuple[str, str]:
        text = str(candidate.get("content") or "")
        page_index = candidate.get("page_index")
        if candidate.get("locator_kind") == "section":
            page_index = None
        chunk_id = hashlib.sha256(
            f"{candidate.get('document_key')}|{candidate.get('locator_kind')}|"
            f"{page_index}|{candidate.get('section')}|{text}".encode(
                "utf-8",
                "replace",
            )
        ).hexdigest()[:32]
        return chunk_id, str(candidate.get("source_digest") or "")


__all__ = ["ChunkIdentity"]
