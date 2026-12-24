"""Document-level language (majority of chunk languages), cached per digest.

There are no per-lane seats, so the document language is
used only for the unified-pool tie-break, the trace, and reports.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Callable, Iterable

from .lanes import chunk_language


def document_language(texts: Iterable[str]) -> str:
    """Majority ``zh``/``en`` over chunk languages; ``other`` chunks are ignored.

    A tie, or no chunk with a language, returns ``other``.
    """
    zh = 0
    en = 0
    for text in texts:
        language = chunk_language(str(text or ""))
        if language == "zh":
            zh += 1
        elif language == "en":
            en += 1
    if zh > en:
        return "zh"
    if en > zh:
        return "en"
    return "other"


class DocumentLanguageCache:
    """Compute a document's language once per ``(document_key, source_digest)``."""

    def __init__(self) -> None:
        self._values: dict[tuple[str, str], str] = {}
        self.loads = 0

    def resolve(
        self,
        document_key: str,
        source_digest: str,
        texts: Callable[[], Iterable[str]],
    ) -> str:
        key = (str(document_key), str(source_digest))
        cached = self._values.get(key)
        if cached is not None:
            return cached
        self.loads += 1
        value = document_language(texts())
        self._values[key] = value
        return value

    def peek(self, document_key: str, source_digest: str) -> str | None:
        """Return the cached value without loading."""
        return self._values.get((str(document_key), str(source_digest)))


__all__ = ["DocumentLanguageCache", "document_language"]
