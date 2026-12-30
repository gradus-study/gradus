"""Translation / compare-duplicate exclusion for incremental uploads.

This module owns the comparison rules used by incremental uploads. It builds the document list
for a literature KB (the existing PDFs plus the batch's new uploads), applies the rules once per
library, and maps the result back to the uploads.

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
from deeptutor.utils import pdf_backend

logger = logging.getLogger(__name__)

LITERATURE_PURPOSE = "literature"
TRANSLATION_REASON = "中英对照翻译版，保留英文原版"
TRANSLATION_TAG = "译本"
CJK_TRANSLATION_MIN = 200
CJK_ORIGINAL_MAX = 50
LEAD_CHARS = 60
#: ``runner`` outcome prefix of a file the decision excluded (the queue maps it to ``excluded``)
EXCLUDED_PREFIX = "excluded: "
#: ``runner`` outcome of an upload whose original is in the same batch and was not ingested: the
#: queue puts it back to ``queued`` without spending an attempt (the next batch decides again)
DEFERRED_PREFIX = "deferred: "
#: the outcome of a file whose library, or whose copy there, is gone
CANCELLED = "cancelled: the document was deleted"

COMPARE_DUPLICATE_REASON = "对照版重复，保留原版"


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
        if (
            not isinstance(raw_name, str)
            or not raw_name.lower().endswith(".pdf")
            or not _safe_rel(raw_name)
        ):
            continue
        if not isinstance(sha, str) or not _SHA_RE.fullmatch(sha):
            continue
        path = kb_dir / "raw" / raw_name
        if not path.is_file():
            continue
        from deeptutor.knowledge.document_registry import document_id_for_path

        try:
            document_id = document_id_for_path(kb_dir / "metadata.json", raw_name)
        except KeyError:
            continue
        entry = meta.get(document_id) if isinstance(meta.get(document_id), dict) else {}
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
    """Drop duplicate translation and comparison PDFs from ``docs``.

    ``kb_plan`` documents always carry ``tags`` (the compare-duplicate rule reads them) and a
    non-empty ``upload_refs`` (stock ``_compare_named`` is ``all(...)``, True for no refs at all,
    which would drop an ordinary document as a "compare" copy).  A document without ``tags`` gets
    ``tags: []``; one without refs gets a single ref named after its raw name (copies; the
    caller's dicts are not changed)."""
    prepared = []
    for doc in docs:
        fixed = doc
        if "tags" not in fixed:
            fixed = {**fixed, "tags": []}
        if not fixed.get("upload_refs"):
            fixed = {**fixed, "upload_refs": [{"filename": str(fixed.get("raw_name") or "")}]}
        prepared.append(fixed)
    return _split_translations(prepared, Path(source_root))


def _pdf_signature(path: Path) -> tuple[int, int, str] | None:
    """Return page count, first-three-page CJK count and normalized first-page lead."""
    try:
        pages = pdf_backend.page_count(path)
        texts = pdf_backend.page_texts(path, list(range(min(3, pages))))
    except Exception:  # noqa: BLE001 - an unreadable PDF has no usable signature
        return None
    cjk = sum(len(re.findall(r"[\u3400-\u4dbf\u4e00-\u9fff]", text)) for text in texts)
    lead = re.sub(r"[\W_]+", "", texts[0]).lower()[:LEAD_CHARS] if texts else ""
    return pages, cjk, lead


def _compare_named(doc: dict) -> bool:
    return all(".compare" in ref["filename"].lower() for ref in doc["upload_refs"])


def _split_translations(
    docs: list[dict], source_root: Path
) -> tuple[list[dict], list[tuple[dict, dict, str]], list[dict]]:
    """Drop translations and ``.compare`` PDFs whose original is in the same library."""
    signatures = {
        doc["sha256"]: _pdf_signature(source_root / doc["source_path"])
        for doc in docs
        if doc["kind"] == "pdf"
    }
    originals: dict[tuple[int, str], dict] = {}
    for doc in docs:
        sig = signatures.get(doc["sha256"])
        if sig and sig[1] < CJK_ORIGINAL_MAX and sig[2]:
            originals.setdefault((sig[0], sig[2]), doc)
    kept: list[dict] = []
    dropped: list[tuple[dict, dict, str]] = []
    lonely: list[dict] = []
    for doc in docs:
        sig = signatures.get(doc["sha256"])
        if not sig or sig[1] <= CJK_TRANSLATION_MIN:
            kept.append(doc)
            continue
        original = originals.get((sig[0], sig[2])) if sig[2] else None
        if original is not None:
            dropped.append((doc, original, TRANSLATION_REASON))
            continue
        doc = {**doc, "tags": sorted(dict.fromkeys([*doc["tags"], TRANSLATION_TAG]))}
        kept.append(doc)
        lonely.append(doc)
    plain: dict[tuple[int, str], dict] = {}
    for doc in kept:
        sig = signatures.get(doc["sha256"])
        if (
            sig
            and sig[2]
            and doc["kind"] == "pdf"
            and not _compare_named(doc)
            and TRANSLATION_TAG not in doc["tags"]
        ):
            plain.setdefault((sig[0], sig[2]), doc)
    final: list[dict] = []
    for doc in kept:
        sig = signatures.get(doc["sha256"])
        twin = plain.get((sig[0], sig[2])) if sig and sig[2] and doc["kind"] == "pdf" else None
        if twin is not None and twin is not doc and _compare_named(doc):
            dropped.append((doc, twin, COMPARE_DUPLICATE_REASON))
            continue
        final.append(doc)
    return final, dropped, lonely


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
    reasons = {
        doc["sha256"]: (reason, orig["sha256"], orig["raw_name"]) for doc, orig, reason in dropped
    }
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
