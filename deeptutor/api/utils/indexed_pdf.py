# MIT-licensed project file (not derived from DeepTutor sources).
"""Sends a PDF and its opening index as if they were one file."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
import re

from starlette.responses import Response, StreamingResponse

from deeptutor.services.rag.opening_index import IndexedPdf, is_unchanged

_CHUNK_BYTES = 64 * 1024
_ONE_RANGE = re.compile(r"\s*bytes\s*=\s*(\d{0,15})\s*-\s*(\d{0,15})\s*", re.ASCII | re.IGNORECASE)


def indexed_pdf_response(
    pdf: IndexedPdf, request_headers: Mapping[str, str], headers: Mapping[str, str]
) -> Response:
    """The whole, or the one part that ``request_headers`` ask for.

    A request for several parts gets the whole, which HTTP allows; the reader never sends one.
    """
    # The version covers the original and how the index is built from it.
    etag = f'"opening-{pdf.version}-{pdf.size}"'
    sent = {**headers, "Accept-Ranges": "bytes", "ETag": etag}
    begin, end = 0, pdf.size
    asked = _ONE_RANGE.fullmatch(request_headers.get("range", ""))
    is_part = (
        asked is not None and any(asked.groups()) and request_headers.get("if-range", etag) == etag
    )
    if is_part:
        first, last = asked.groups()
        if first:
            begin, end = int(first), min(int(last or pdf.size) + 1, pdf.size)
            if last and int(last) < begin:  # Not a range at all, so there is nothing to refuse.
                is_part, begin, end = False, 0, pdf.size
        else:
            begin = max(0, pdf.size - int(last))
        if is_part and begin >= pdf.size:
            return Response(status_code=416, headers={"Content-Range": f"bytes */{pdf.size}"})
    if is_part:
        sent["Content-Range"] = f"bytes {begin}-{end - 1}/{pdf.size}"
    sent["Content-Length"] = str(end - begin)
    return StreamingResponse(
        _read(pdf, begin, end),
        status_code=206 if is_part else 200,
        media_type="application/pdf",
        headers=sent,
    )


def _read(pdf: IndexedPdf, begin: int, end: int) -> Iterator[bytes]:
    for path, starts, size in (
        (pdf.original, 0, pdf.original_size),
        (pdf.tail, pdf.original_size, pdf.tail_size),
    ):
        at, stop = max(begin - starts, 0), min(end - starts, size)
        if at >= stop:
            continue
        with path.open("rb") as file:
            # Replaced since the headers were made: better a broken answer than a mixed one.
            if not is_unchanged(pdf):
                raise RuntimeError("The file was replaced while it was sent")
            file.seek(at)
            while at < stop:
                chunk = file.read(min(_CHUNK_BYTES, stop - at))
                if not chunk:
                    raise RuntimeError("The file became shorter while it was sent")
                at += len(chunk)
                yield chunk
