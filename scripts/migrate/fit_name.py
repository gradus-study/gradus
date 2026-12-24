# MIT-licensed project file (not derived from DeepTutor sources).
"""Linux-safe file names for the KB migration.

The OCR pipeline that stages the files is a separate repository, gradus-ocr
(``ocr_serving/rescan/stage.py``); this one must not import it. ``fit_name`` and ``MAX_NAME_BYTES`` below are
verbatim copies from ``scripts/rescan/stage.py`` at DT commit ``acd4e09e7c99f96f28739d7a4df64344063da6b0``
(lines 58 and 61-73). ``FIT_NAME_SHA256`` pins the function's source text (``ast.get_source_segment``);
``tests/scripts/migrate/test_fit_name_copy.py`` checks it, so the KB plan's file names stay identical to the
pipeline's staging names.
"""

from __future__ import annotations

from pathlib import Path

#: sha256 of the source text of ``fit_name`` (identical in ocr_serving/rescan/stage.py)
FIT_NAME_SHA256 = "fa2b3632cbcf9d4f828cd8d1badd30f2345e5c90201a2ca1e74e9a9ac0b52632"

MAX_NAME_BYTES = 255


def fit_name(name: str, sha: str, *, force_hash: bool = False) -> str:
    """A filename valid on Linux (<= 255 UTF-8 bytes). Over-long names are cut at a character
    boundary and get ``_<sha8>`` before the extension; ``force_hash`` adds the hash regardless."""
    path = Path(name)
    suffix, stem = path.suffix, path.stem
    if len(suffix.encode("utf-8")) > 16:
        suffix, stem = "", name
    if not force_hash and len(name.encode("utf-8")) <= MAX_NAME_BYTES:
        return name
    tag = f"_{sha[:8]}"
    budget = MAX_NAME_BYTES - len(suffix.encode("utf-8")) - len(tag.encode("utf-8"))
    stem = stem.encode("utf-8")[:budget].decode("utf-8", errors="ignore")
    return f"{stem}{tag}{suffix}"
