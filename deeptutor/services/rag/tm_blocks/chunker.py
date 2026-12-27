"""Chunk page text while retaining the exact source block coverage."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from dataclasses import dataclass

from .page_text import PageText


@dataclass(frozen=True, slots=True)
class TmChunkText:
    """One chunk's stored source view next to the plain text search indexes.

    ``content`` is the chunk column the writer prompt reads, and it is also
    what snippets, :class:`ChunkIdentity`, and the citation/position heuristics
    consume, so table blocks render there as Markdown. ``search_text`` is the
    unchanged plain slice that FTS tokenises.
    """

    content: str
    search_text: str
    block_ids: tuple[str, ...] = ()
    reference_text: str = ""


class TmBlocksChunker:
    """Apply the existing character chunker and attach overlapping block ids."""

    def __init__(
        self,
        *,
        size: int | None = None,
        overlap: int | None = None,
    ) -> None:
        from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage

        self.size = storage.CHUNK_SIZE if size is None else size
        self.overlap = storage.CHUNK_OVERLAP if overlap is None else overlap
        self.step = max(1, self.size - self.overlap)

    def chunks(
        self,
        page: PageText,
        *,
        include_reference: bool = False,
    ) -> list[tuple]:
        """Return ``(plain_text, block_ids[, reference_text])`` for each chunk."""
        views = self.views(page, include_reference=include_reference)
        if include_reference:
            return [
                (view.search_text, list(view.block_ids), view.reference_text)
                for view in views
            ]
        return [(view.search_text, list(view.block_ids)) for view in views]

    def views(
        self,
        page: PageText,
        *,
        include_reference: bool = False,
    ) -> list[TmChunkText]:
        """Return each chunk's writer-facing ``content`` and plain ``search_text``.

        Chunk offsets are computed on the page's plain text, exactly as the FTS
        index always saw it, so ``search_text`` is byte-identical to the old
        chunk content. Only ``content`` picks up Markdown tables; every other
        consumer of the stored source view (snippets, ``ChunkIdentity``,
        citation/position heuristics) sees the same changed value the writer
        does, while FTS tokenisation stays on ``search_text``.
        """
        from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage

        values = storage.chunk_page(
            page.text,
            size=self.size,
            overlap=self.overlap,
        )
        if len(page.text) <= self.size:
            starts = [0] if page.text.strip() else []
        else:
            starts = [
                start
                for start in range(0, len(page.text), self.step)
                if page.text[start : start + self.size].strip()
            ]
        if len(values) != len(starts):
            raise ValueError("chunk_page returned unexpected chunk offsets")
        chunks: list[TmChunkText] = []
        spans = getattr(page, "block_spans", [])
        reference_spans = getattr(page, "reference_spans", [])
        writer_slice = getattr(page, "writer_slice", None)
        for value, start in zip(values, starts, strict=True):
            end = min(start + self.size, len(page.text))
            block_ids = [
                block_id
                for block_id, block_start, block_end in spans
                if block_start < block_end
                and max(start, block_start) < min(end, block_end)
            ]
            reference_text = ""
            if include_reference:
                reference_text = "\n".join(
                    page.text[max(start, block_start) : min(end, block_end)]
                    for block_id, block_start, block_end in reference_spans
                    if block_start < block_end
                    and max(start, block_start) < min(end, block_end)
                )
            chunks.append(
                TmChunkText(
                    content=(
                        writer_slice(start, end)
                        if callable(writer_slice)
                        else value
                    ),
                    search_text=value,
                    block_ids=tuple(block_ids),
                    reference_text=reference_text,
                )
            )
        return chunks


__all__ = ["TmBlocksChunker", "TmChunkText"]
