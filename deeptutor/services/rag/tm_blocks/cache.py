"""Atomic on-disk cache for versioned block documents."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import os
from pathlib import Path
import tempfile

from .models import TmBlocksDocument


class TmBlocksCache:
    """Cache converted documents by source, parser, and adapter identity."""

    def __init__(self, cache_root: str | Path) -> None:
        self.cache_root = Path(cache_root)

    def path(
        self,
        source_hash: str,
        parser_signature: str,
        adapter_name: str,
        adapter_version: str,
    ) -> Path:
        return (
            self.cache_root
            / "tm_blocks"
            / source_hash
            / parser_signature
            / f"{adapter_name}@{adapter_version}.json"
        )

    def lookup(
        self,
        source_hash: str,
        parser_signature: str,
        adapter_name: str,
        adapter_version: str,
    ) -> TmBlocksDocument | None:
        target = self.path(
            source_hash,
            parser_signature,
            adapter_name,
            adapter_version,
        )
        try:
            document = TmBlocksDocument.from_json(target.read_bytes())
            if (
                document.source.source_hash != source_hash
                or document.source.parser_signature != parser_signature
                or document.adapter.name != adapter_name
                or document.adapter.version != adapter_version
            ):
                return None
            return document
        except (OSError, ValueError):
            return None

    def store(self, document: TmBlocksDocument) -> Path:
        document.validate_integrity()
        target = self.path(
            document.source.source_hash,
            document.source.parser_signature,
            document.adapter.name,
            document.adapter.version,
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=target.parent,
                prefix=f".{target.name}.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                temporary = handle.name
                handle.write(document.to_json())
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, target)
            temporary = None
            return target
        finally:
            if temporary is not None:
                Path(temporary).unlink(missing_ok=True)


__all__ = ["TmBlocksCache"]
