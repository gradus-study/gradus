# Modified by the Gradus project, 2026.
"""Shared HTTP header builders.

Small, boring, and easy to get wrong in ways that only show up for non-English
users — so they live in one place rather than once per router.
"""

from __future__ import annotations

import re
from urllib.parse import quote

# C0 control characters (incl. CR/LF) have no place in a header value.
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def content_disposition(filename: str, *, disposition: str = "inline") -> str:
    """Build a Content-Disposition header that survives non-ASCII filenames.

    HTTP/1.1 headers are latin-1, so dropping a Chinese / accented filename
    straight into ``filename="..."`` blows up with UnicodeEncodeError. RFC
    6266 / RFC 5987 cover this: emit ``filename*=UTF-8''<percent-encoded>``
    plus an ASCII fallback on ``filename=`` for legacy clients.
    """
    ascii_fallback = filename.encode("ascii", errors="replace").decode("ascii")
    # Quotes / backslashes break the simple-quoted-string form; collapse them.
    ascii_fallback = ascii_fallback.replace('"', "_").replace("\\", "_")
    # Strip CR/LF and other control chars so the header value stays single-line
    # (a raw newline is a malformed header / response-splitting shape).
    ascii_fallback = _CONTROL_CHARS.sub("_", ascii_fallback)
    encoded = quote(filename, safe="")
    return f"{disposition}; filename=\"{ascii_fallback}\"; filename*=UTF-8''{encoded}"


def inline_file_headers(media_type: str, *, allow_scripts: bool = False) -> dict[str, str]:
    """Headers for a user- or model-supplied file served inline from the app origin.

    HTML, SVG and other XML can carry scripts. ``sandbox`` gives such a page an
    opaque origin when it is opened directly, so it cannot act with the reader's
    login. ``<img>`` previews and previews that fetch the text are unaffected,
    and other types get no policy because browsers refuse to show a sandboxed PDF.

    Args:
        media_type: The type the file is served as; ``nosniff`` holds browsers to it.
        allow_scripts: Let the page run its own scripts inside the opaque origin.
    """
    headers = {"X-Content-Type-Options": "nosniff"}
    if any(kind in media_type.lower() for kind in ("html", "xml")):
        headers["Content-Security-Policy"] = (
            "sandbox allow-scripts"
            if allow_scripts
            else "sandbox; default-src 'none'; img-src data: blob:; style-src 'unsafe-inline'"
        )
    return headers


__all__ = ["content_disposition", "inline_file_headers"]
