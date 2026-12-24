"""Translation / compare-duplicate exclusion for incremental uploads.

Reuses ``scripts.migrate.kb_plan._split_translations`` through the module attribute, so the
rules (and any later change to them) are exactly those of the KB plan.  Nothing here is
reimplemented: this module only builds the document list the stock function expects (the KB's
existing PDFs plus the batch's new uploads), calls it once per literature KB and maps the
result back to the uploads.

Read-only: PDFs, the KB's sha records (``kb_hashes``) and ``doc_meta.json`` are read; nothing is written and a
missing KB directory is not created.  No network, no LLM.  Any failure keeps the upload.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from dataclasses import dataclass
import json
import logging
from pathlib import Path, PurePosixPath
import re

from deeptutor.services.rag.doc_weights import kb_config_entry
from deeptutor.services.rag.upload_refs import UploadRefs

from .scripts_path import ensure_scripts_importable

logger = logging.getLogger(__name__)

LITERATURE_PURPOSE = "literature"
#: ``runner`` outcome prefix of a file the decision excluded (the queue maps it to ``excluded``)
EXCLUDED_PREFIX = "excluded: "
#: ``runner`` outcome of an upload whose original is in the same batch and was not ingested: the
#: queue puts it back to ``queued`` without spending an attempt (the next batch decides again)
DEFERRED_PREFIX = "deferred: "
#: the outcome of a file whose library, or whose copy there, is gone
CANCELLED = "cancelled: the document was deleted"

_COMPARE_MARK = ".compare"
_STOCK_CONSTANTS = ("TRANSLATION_TAG", "TRANSLATION_REASON", "COMPARE_DUPLICATE_REASON")


def _plan():
    """``scripts.migrate.kb_plan`` (imported on first use: the queue imports this module)."""
    ensure_scripts_importable()
    from scripts.migrate import kb_plan

    return kb_plan


def __getattr__(name: str):
    """``TRANSLATION_TAG``, ``TRANSLATION_REASON``, ``COMPARE_DUPLICATE_REASON``: the stock strings, not copied."""
    if name in _STOCK_CONSTANTS:
        return getattr(_plan(), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


@dataclass(frozen=True)
class Upload:
    file_id: str
    kb_base: Path
    kb_id: str
    raw_name: str
    sha256: str
    source_pdf: Path
    #: original filenames of the upload (empty: the raw name is used)
    filenames: tuple[str, ...] = ()
    #: raw name of the KB document this upload replaces (not a comparison original)
    replaces: str | None = None


@dataclass(frozen=True)
class Decision:
    action: str  # "keep" | "excluded"
    reason: str | None = None
    tags: tuple[str, ...] = ()
    #: for an exclusion: ``"kb"`` (the original is a KB document) or ``"batch"`` (a same-batch
    #: upload; the runner defers the file until that original is ingested); ``""`` otherwise
    basis: str = ""
    #: raw name of the matched original (exclusions only)
    original: str | None = None


_KEEP = Decision("keep", None, ())
_SHA_RE = re.compile(r"[0-9a-f]{64}")


# --------------------------------------------------------------------------- helpers


def is_literature_kb(kb_base: Path, kb_id: str) -> bool:
    """The library's own ``purpose`` setting is ``"literature"`` (read at call time).

    Without the setting, or when the settings cannot be read, the library is not literature and
    its uploads are all kept."""
    return kb_config_entry(Path(kb_base), str(kb_id)).get("purpose") == LITERATURE_PURPOSE


def compare_named(filenames) -> bool:
    """True when every name carries the ``.compare`` marker; no name at all is never compare-named.

    Stock ``_compare_named`` is ``all(...)`` over the refs, which is True for an empty list; that
    must not exclude an upload that merely has no upload refs."""
    names = [str(n) for n in (filenames or ())]
    return bool(names) and all(_COMPARE_MARK in name.lower() for name in names)


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _safe_rel(name: str) -> bool:
    parts = PurePosixPath(name).parts
    return bool(parts) and not PurePosixPath(name).is_absolute() and ".." not in parts


def existing_documents(kb_dir: Path) -> list[dict]:
    """The KB's PDFs (``kb_hashes.kb_content_hashes``: works on stock-built KBs too), as kb_plan
    documents.

    Each dict has ``raw_name, sha256, kind, source_path`` (absolute POSIX), ``upload_refs``
    (never empty: the recorded filenames, else the raw name) and ``tags``."""
    from .kb_hashes import kb_content_hashes

    kb_dir = Path(kb_dir)
    hashes = kb_content_hashes(kb_dir)
    if not hashes:
        return []
    meta = _read_json(kb_dir / "doc_meta.json")
    out: list[dict] = []
    for raw_name, sha in sorted(hashes.items()):
        if not isinstance(raw_name, str) or not raw_name.lower().endswith(".pdf") or not _safe_rel(raw_name):
            continue
        if not isinstance(sha, str) or not _SHA_RE.fullmatch(sha):
            continue
        path = kb_dir / "raw" / raw_name
        if not path.is_file():
            continue
        entry = meta.get(raw_name) if isinstance(meta.get(raw_name), dict) else {}
        refs = [
            {"filename": str(ref["filename"])}
            for ref in UploadRefs.read(entry, where=f"doc_meta[{raw_name!r}]")
            if ref.get("filename")
        ] or [{"filename": raw_name}]
        tags = [str(t) for t in (entry.get("tags") or []) if isinstance(t, str)]
        out.append(
            {
                "raw_name": raw_name,
                "sha256": str(sha),
                "kind": "pdf",
                "source_path": path.resolve().as_posix(),
                "upload_refs": refs,
                "tags": tags,
            }
        )
    return out


def split_translations(docs: list[dict], source_root: Path) -> tuple[list, list, list]:
    """``kb_plan._split_translations`` on ``docs``.

    ``kb_plan`` documents always carry ``tags`` (the compare-duplicate rule reads them) and a
    non-empty ``upload_refs`` (stock ``_compare_named`` is ``all(...)``, True for no refs at all,
    which would drop an ordinary document as a "compare" copy).  A document without ``tags`` gets
    ``tags: []``; one without refs gets a single ref named after its raw name (copies; the
    caller's dicts are not changed)."""
    kb_plan = _plan()
    prepared = []
    for doc in docs:
        fixed = doc
        if "tags" not in fixed:
            fixed = {**fixed, "tags": []}
        if not fixed.get("upload_refs"):
            fixed = {**fixed, "upload_refs": [{"filename": str(fixed.get("raw_name") or "")}]}
        prepared.append(fixed)
    return kb_plan._split_translations(prepared, Path(source_root))


# --------------------------------------------------------------------------- decision


def decide_kb(kb_dir: Path, uploads: list[Upload]) -> dict[str, Decision]:
    """The decisions of one literature KB's uploads (one stock split; the caller checks the KB)."""
    existing = existing_documents(kb_dir)
    out: dict[str, Decision] = {}
    # Same content as a KB document: the earlier decision stands, no judgement.
    known = {doc["sha256"] for doc in existing}
    fresh: list[Upload] = []
    for upload in uploads:
        if upload.sha256 in known:
            out[upload.file_id] = _KEEP
        else:
            fresh.append(upload)
    if not fresh:
        return out
    # Only a replaced document leaves the comparison set; a plain raw-name collision does not.
    removed = {u.replaces for u in fresh if u.replaces}
    docs = [doc for doc in existing if doc["raw_name"] not in removed]
    members: dict[str, list[Upload]] = {}
    for upload in sorted(fresh, key=lambda u: (u.raw_name, u.sha256, u.file_id)):
        members.setdefault(upload.sha256, []).append(upload)
    for sha, group in members.items():
        names = [n for u in group for n in (u.filenames or (u.raw_name,))]
        docs.append(
            {
                "raw_name": group[0].raw_name,
                "sha256": sha,
                "kind": "pdf",
                "source_path": Path(group[0].source_pdf).resolve().as_posix(),
                "upload_refs": [{"filename": n} for n in dict.fromkeys(names)],
                "tags": [],
            }
        )
    docs.sort(key=lambda d: (d["raw_name"], d["sha256"]))
    _kept, dropped, lonely = split_translations(docs, Path("/"))
    reasons = {doc["sha256"]: (reason, orig["sha256"], orig["raw_name"]) for doc, orig, reason in dropped}
    tagged = {doc["sha256"]: tuple(doc["tags"]) for doc in lonely}
    for sha, group in members.items():
        if sha in reasons:
            reason, original_sha, original_name = reasons[sha]
            basis = "batch" if original_sha in members else "kb"
            decision = Decision("excluded", reason, (), basis, original_name)
        elif sha in tagged:
            decision = Decision("keep", None, tagged[sha])
        else:
            decision = _KEEP
        for upload in group:
            out[upload.file_id] = decision
    return out


def decide_batch(uploads) -> dict[str, Decision]:
    """``{file_id: Decision}`` for a batch; the stock split runs once per literature KB.

    Non-literature KBs are kept without opening any PDF.  Any error keeps the KB's uploads."""
    result: dict[str, Decision] = {}
    groups: dict[tuple[str, str], list[Upload]] = {}
    for upload in list(uploads):
        if not is_literature_kb(upload.kb_base, upload.kb_id):
            result[upload.file_id] = _KEEP
            continue
        groups.setdefault((str(upload.kb_base), upload.kb_id), []).append(upload)
    for (base, kb_id), group in groups.items():
        try:
            result.update(decide_kb(Path(base) / kb_id, group))
        except Exception:  # noqa: BLE001 - failure keeps the file (never a wrong exclusion)
            logger.exception("translation decision failed for %s; its uploads are kept", kb_id)
            for upload in group:
                result[upload.file_id] = _KEEP
    return result
