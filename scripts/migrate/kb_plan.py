# MIT-licensed project file (not derived from DeepTutor sources).
"""Build the migrated-KB plan from the rescan inventory.

``build_plan`` maps each OWUI inventory row to a target DeepTutor KB (``--mapping``, a
``kb_mapping`` JSON file that belongs to the deployment), finds its real source file (staged
PDF first, then the OWUI original), names it for ``<kb>/raw/`` and writes a deterministic
``kb_plan.json`` plus a human-readable ``kb_plan.md`` beside it. Nothing here parses or indexes a document.

Command line::

    python -m scripts.migrate.kb_plan --inventory INV --staging-map MAP --source-root DIR \
        --mapping kb_mapping.json --out kb_plan.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import sys
from typing import Any

from deeptutor.utils import pdf_backend
from scripts.migrate.fit_name import fit_name

SCHEMA = "kb_plan"
VERSION = 1
MAPPING_SCHEMA = "kb_mapping"
ALLOWED_SUFFIXES = {".pdf": "pdf", ".md": "md", ".txt": "txt"}
#: Physical directory of the original Open WebUI uploads in the migration source tree. This tool reads
#: that existing tree, so the name stays; the ``upload_refs`` field written from it does not carry it.
OWUI_DIRNAME = "owui_uploads"
PLAN_MD_NAME = "kb_plan.md"

_UUID_PREFIX = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}_")
_OWUI_KB = re.compile(r"^KB-\d+")
_CJK = re.compile("[\u3400-\u4dbf\u4e00-\u9fff]")
STAGING_SCHEMA = "staging_map"
TRANSLATION_REASON = "中英对照翻译版，保留英文原版"
TRANSLATION_TAG = "译本"
CJK_TRANSLATION_MIN = 200  # more CJK chars than this in the first 3 pages: a translation
CJK_ORIGINAL_MAX = 50  # fewer than this: an original
LEAD_CHARS = 60
TITLE_MAX_CHARS = 120
MAX_TOKEN_CHARS = 24  # a longer word-less run is run-together text, not a title
COMPARE_DUPLICATE_REASON = "对照版重复，保留原版"
_HEADER_LINE = re.compile(
    r"\(\s*(?:19|20)\d{2}\s*\)|\b\d+\s*\(\d+\)|\b(?:19|20)\d{2}\b.{0,40}\b\d+\s*[-–]\s*\d+\b|"
    r"doi\b|https?://|www\.|journal|issn|©|✉|@|copyright|\bvol(ume)?\b|received|accepted|"
    r"available online|elsevier|springer|wiley|open access|sciencedirect|pubmed|\bpp?\.\s*\d|"
    r"^(original|research|review|brief|short|case)\s+(article|communication|report|study)s?$|"
    r"^(correspondence|letter|editorial|commentary|abstract)$",
    re.IGNORECASE,
)
_SOURCE_KIND_RANK = {"syllabus": 0, "note": 1}


class MappingError(ValueError):
    """The mapping file does not fit the inventory (reported, never guessed)."""


class StagingMapError(ValueError):
    """The staging map is missing or is not a staging_map file."""


def _load_json(path: Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def owui_kb_id(row: dict[str, Any]) -> str:
    """``KB-201`` from a label such as ``KB-201 医学笔记``."""
    label = str(row.get("kb") or "")
    found = _OWUI_KB.match(label)
    return found.group(0) if found else label


def _row_stem(row: dict[str, Any]) -> str:
    """Filename without the row's extension and without a leading ``<uuid>_``."""
    name = _UUID_PREFIX.sub("", str(row.get("filename") or ""), count=1)
    ext = str(row.get("ext") or "")
    if ext and name.lower().endswith(ext.lower()):
        return name[: -len(ext)]
    return name


def _resolve_matches(entries: list[dict[str, Any]], rows: list[dict[str, Any]], section: str) -> dict[str, dict]:
    """``file_id -> entry`` for one mapping section. ``file_id`` wins over ``filename``.

    A ``file_id`` or ``filename`` that matches zero rows, or (filename only) more than one
    row, is an error: the match is reported, never guessed.
    """
    by_id: dict[str, list[dict[str, Any]]] = {}
    by_name: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_id.setdefault(str(row.get("file_id")), []).append(row)
        by_name.setdefault(str(row.get("filename")), []).append(row)
    resolved: dict[str, dict] = {}
    problems: list[str] = []
    for index, entry in enumerate(entries):
        match = entry.get("match") or {}
        if match.get("file_id"):
            hits = by_id.get(str(match["file_id"]), [])
            label = f"file_id={match['file_id']}"
        elif match.get("filename"):
            hits = by_name.get(str(match["filename"]), [])
            label = f"filename={match['filename']!r}"
        else:
            problems.append(f"{section}[{index}]: match needs file_id or filename")
            continue
        if len(hits) != 1:
            problems.append(f"{section}[{index}] {label}: matched {len(hits)} rows, expected exactly 1")
            continue
        file_id = str(hits[0]["file_id"])
        if file_id in resolved:
            problems.append(f"{section}[{index}] {label}: row {file_id} is matched by two entries")
            continue
        resolved[file_id] = entry
    if problems:
        raise MappingError("; ".join(problems))
    return resolved


def _base_raw_name(row: dict[str, Any], kind: str) -> str:
    stem = _row_stem(row)
    suffix = f".{kind}"
    if stem.lower().endswith(suffix):
        return stem
    return stem + suffix


def _source_for_row(
    row: dict[str, Any], staging: dict[str, Any], source_root: Path
) -> tuple[dict[str, str] | None, str]:
    """``({source_path, sha256, kind}, "")`` or ``(None, reason)``."""
    file_id = str(row.get("file_id"))
    status = str(row.get("status") or "")
    staged = staging.get(file_id)
    if isinstance(staged, dict) and staged.get("staged_path") and staged.get("sha256"):
        rel = str(staged["staged_path"])
        if (source_root / rel).is_file():
            return {"source_path": rel, "sha256": str(staged["sha256"]), "kind": "pdf"}, ""
        return None, f"staged PDF listed in the staging map is missing on disk: {rel}"
    filename = str(row.get("filename") or "")
    rel = f"{OWUI_DIRNAME}/{file_id}_{filename}"
    path = source_root / rel
    if path.is_file():
        kind = ALLOWED_SUFFIXES.get(str(row.get("ext") or "").lower())
        if kind is None:
            return None, f"OWUI original has unsupported suffix {row.get('ext')!r}"
        return {"source_path": rel, "sha256": _sha256(path), "kind": kind}, ""
    return None, f"no staged PDF and no OWUI original (inventory status {status or 'unknown'})"


def build_plan(
    inventory_path: Path,
    staging_map_path: Path,
    source_root: Path,
    mapping_path: Path,
    out_json: Path | None = None,
) -> dict:
    """Plan dict ``{schema, version, kbs, excluded, unresolved}``; see the module docstring."""
    source_root = Path(source_root)
    rows = list(_load_json(inventory_path).get("rows") or [])
    staging_path = Path(staging_map_path)
    if not staging_path.is_file():
        raise StagingMapError(f"staging map not found: {staging_path}")
    staging_payload = _load_json(staging_path)
    if not isinstance(staging_payload, dict) or staging_payload.get("schema") != STAGING_SCHEMA:
        raise StagingMapError(f"{staging_path} is not a {STAGING_SCHEMA} file")
    staging = staging_payload.get("files", {})
    mapping = _load_json(mapping_path)
    if mapping.get("schema") != MAPPING_SCHEMA:
        raise MappingError(f"{mapping_path} is not a {MAPPING_SCHEMA} file")
    kb_meta: dict[str, dict[str, Any]] = mapping["kbs"]
    targets: dict[str, str] = mapping.get("owui_kb_targets", {})
    default_tags: dict[str, list[str]] = mapping.get("default_tags", {})
    disciplines: dict[str, str] = mapping.get("discipline_by_owui_kb", {})
    source_kinds: dict[str, str] = mapping.get("source_kind_by_owui_kb", {})
    overrides = _resolve_matches(mapping.get("overrides", []), rows, "overrides")
    excludes = _resolve_matches(mapping.get("exclude", []), rows, "exclude")
    for entry in overrides.values():
        if entry.get("kb") not in kb_meta:
            raise MappingError(f"override targets unknown KB {entry.get('kb')!r}")
    for kb in targets.values():
        if kb not in kb_meta:
            raise MappingError(f"owui_kb_targets names unknown KB {kb!r}")

    excluded: list[dict[str, str]] = []
    unresolved: list[dict[str, str]] = []
    pending: dict[str, list[dict[str, Any]]] = {}

    def record(bucket: list[dict[str, str]], row: dict[str, Any], reason: str) -> None:
        bucket.append(
            {
                "kb": owui_kb_id(row),
                "filename": str(row.get("filename") or ""),
                "file_id": str(row.get("file_id") or ""),
                "reason": reason,
            }
        )

    for row in rows:
        file_id = str(row.get("file_id"))
        owui_kb = owui_kb_id(row)
        if file_id in excludes:
            record(excluded, row, str(excludes[file_id].get("reason") or "excluded by mapping"))
            continue
        override = overrides.get(file_id, {})
        target = override.get("kb") or targets.get(owui_kb)
        if target is None:
            record(unresolved, row, f"no target KB mapped for {owui_kb}")
            continue
        ext = str(row.get("ext") or "").lower()
        if file_id not in staging and ext and ext not in ALLOWED_SUFFIXES:
            record(excluded, row, f"unsupported source type {ext} (library_search accepts .pdf, .md, .txt)")
            continue
        source, reason = _source_for_row(row, staging, source_root)
        if source is None:
            record(unresolved, row, reason)
            continue
        base_name, name_source = _base_raw_name(row, source["kind"]), "filename"
        if source["kind"] == "pdf" and _meaningless_stem(_row_stem(row)):
            title = _title_from_pdf(source_root / source["source_path"])
            if title:
                base_name = fit_name(f"{title}.pdf", source["sha256"], force_hash=True)
                name_source = "pdf_title"
            else:
                base_name = fit_name("untitled.pdf", source["sha256"], force_hash=True)
                name_source = "untitled"
        if source["kind"] == "pdf" and override.get("title"):
            # an explicit title (taken from the OCR doc_title block) beats any derived name
            base_name = fit_name(f"{_clean_title(str(override['title']))}.pdf", source["sha256"], force_hash=True)
            name_source = "doc_title"
        tags = list(default_tags.get(owui_kb, [])) + list(override.get("tags", []))
        tags = sorted(dict.fromkeys(tags))
        if "大纲" in tags:
            source_kind = "syllabus"
        else:
            source_kind = source_kinds.get(owui_kb) or kb_meta[target]["purpose"]
        pending.setdefault(target, []).append(
            {
                **source,
                "base_name": base_name,
                "name_source": name_source,
                "upload_ref": {"kb": owui_kb, "file_id": file_id, "filename": str(row.get("filename") or "")},
                "tags": tags,
                "discipline": override.get("discipline") or disciplines.get(owui_kb),
                "source_kind": source_kind,
            }
        )

    kbs: dict[str, Any] = {}
    merge_conflicts: list[dict[str, Any]] = []
    orphans: list[dict[str, str]] = []
    for kb_id in sorted(pending):
        documents, conflicts = _finish_documents(pending[kb_id])
        merge_conflicts += [{"kb": kb_id, **conflict} for conflict in conflicts]
        if kb_meta[kb_id]["purpose"] == "literature":
            documents, dropped, lonely = _split_translations(documents, source_root)
            for doc, original, reason in dropped:
                for ref in doc["upload_refs"]:
                    excluded.append(
                        {
                            "kb": ref["kb"],
                            "filename": ref["filename"],
                            "file_id": ref["file_id"],
                            "reason": reason,
                            "sha256": doc["sha256"],
                            "original": original["raw_name"],
                        }
                    )
            orphans += [{"kb": kb_id, "raw_name": d["raw_name"], "sha256": d["sha256"]} for d in lonely]
        kbs[kb_id] = {
            "display_name": kb_meta[kb_id]["display_name"],
            "purpose": kb_meta[kb_id]["purpose"],
            "tag_weights": dict(kb_meta[kb_id].get("tag_weights", {})),
            "documents": documents,
        }
    order = lambda item: (item["kb"], item["filename"], item["file_id"])  # noqa: E731
    plan = {
        "schema": SCHEMA,
        "version": VERSION,
        "kbs": kbs,
        "excluded": sorted(excluded, key=order),
        "unresolved": sorted(unresolved, key=order),
        "merge_conflicts": sorted(merge_conflicts, key=lambda c: (c["kb"], c["raw_name"], c["field"])),
        "translations_without_original": sorted(orphans, key=lambda o: (o["kb"], o["raw_name"])),
    }
    if out_json is not None:
        out_json = Path(out_json)
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (out_json.parent / PLAN_MD_NAME).write_text(render_markdown(plan), encoding="utf-8")
    return plan


def _meaningless_stem(stem: str) -> bool:
    """True when, without ``.compare``, the stem has no letter and no digit (``_``, punctuation)."""
    return re.search(r"[^\W_]", re.sub(r"\.compare", "", stem, flags=re.IGNORECASE)) is None


def _pdf_lines(path: Path) -> list[dict[str, Any]]:
    """First-page text lines in reading order: ``size``, ``text``, ``y0``, ``y1``.

    A line whose first span is one large letter followed by smaller text (an inline drop cap)
    gets the size of the smaller text, so the cap does not make it the "largest" line.
    """
    try:
        if pdf_backend.page_count(path) == 0:
            return []
        raw_lines = pdf_backend.page_text_lines(path, 0)
    except Exception:  # noqa: BLE001 - an unreadable PDF just has no title
        return []
    lines: list[dict[str, Any]] = []
    for line in raw_lines:
        all_spans = [span for span in line.get("spans", []) if str(span.get("text", ""))]
        spans = [span for span in all_spans if str(span["text"]).strip()]
        text = " ".join("".join(str(span["text"]) for span in all_spans).split())
        if not text:
            continue
        sizes = [float(span["size"]) for span in spans]
        if (
            len(spans) > 1
            and len(str(spans[0]["text"]).strip()) == 1
            and sizes[0] >= 1.3 * max(sizes[1:])
        ):
            sizes = sizes[1:]
            # The cap is the word's first letter. Drop the word break PDFium synthesized after
            # it, but keep a space the PDF draws ("A TALE" stays two words).
            cap_at = all_spans.index(spans[0])
            after = all_spans[cap_at + 1 : cap_at + 2]
            if (
                str(spans[0]["text"]) == str(spans[0]["text"]).rstrip()
                and after
                and after[0].get("generated")
            ):
                cap = str(spans[0]["text"]).strip()
                text = cap + text[len(cap) :].lstrip()
        _x0, y0, _x1, y1 = line.get("bbox", (0, 0, 0, 0))
        lines.append({"size": round(max(sizes), 1), "text": text, "y0": float(y0), "y1": float(y1)})
    return lines


def _clean_title(text: str) -> str:
    text = re.sub(r'[\x00-\x1f/\\:*?"<>|]+', " ", text)
    text = " ".join(text.split()).strip(" ._-")
    if len(text) > TITLE_MAX_CHARS:
        cut = text[:TITLE_MAX_CHARS]
        text = cut.rsplit(" ", 1)[0] if " " in cut else cut
    return text.strip(" ._-")


def _is_header(text: str) -> bool:
    """Journal, citation and running-head lines, and run-together text with no word breaks."""
    if _HEADER_LINE.search(text):
        return True
    if _CJK.search(text):
        return False
    return max((len(token) for token in text.split()), default=0) > MAX_TOKEN_CHARS


def _title_from_pdf(path: Path) -> str:
    """A filename-safe title from page 1.

    The title is the largest-font line that is at least 8 chars and not a header (see
    ``_is_header``); consecutive, vertically adjacent lines of the same size (+-0.5 pt) are
    joined, and a detached large drop-cap letter before the line is put back in front. If
    nothing qualifies, the first non-header line of at least 8 chars is used. Deterministic;
    ``""`` when the page has no usable text.
    """
    lines = _pdf_lines(path)
    eligible = [
        i
        for i, line in enumerate(lines)
        # a one-token line is a logo, running head or section label, not a title
        if len(line["text"]) >= 8
        and not _is_header(line["text"])
        and (" " in line["text"] or _CJK.search(line["text"]))
    ]
    if not eligible:
        return ""
    best = eligible[0]
    for index in eligible:
        if lines[index]["size"] > lines[best]["size"]:
            best = index
    size = lines[best]["size"]
    first = best
    while (
        first > 0
        and abs(lines[first - 1]["size"] - size) <= 0.5
        and lines[first]["y0"] - lines[first - 1]["y1"] <= size * 1.2
        and len(lines[first - 1]["text"]) >= 8
        and not _is_header(lines[first - 1]["text"])
    ):
        first -= 1
    parts = [lines[first]["text"]]
    last = first
    while (
        last + 1 < len(lines)
        and abs(lines[last + 1]["size"] - size) <= 0.5
        and lines[last + 1]["y0"] - lines[last]["y1"] <= size * 1.2
        and len(lines[last + 1]["text"]) >= 8
        and not _is_header(lines[last + 1]["text"])
        and len(" ".join(parts)) < TITLE_MAX_CHARS
    ):
        last += 1
        parts.append(lines[last]["text"])
    title = " ".join(parts)
    for cap in lines:  # a detached drop cap: one large letter beside the first line
        if (
            len(cap["text"]) == 1
            and cap["text"].isalpha()
            and cap["size"] >= 1.3 * size
            and cap["y0"] <= lines[first]["y1"]
            and cap["y1"] >= lines[first]["y0"]
        ):
            title = cap["text"] + title
            break
    return _clean_title(title)


def _pdf_signature(path: Path) -> tuple[int, int, str] | None:
    """``(page count, CJK chars in the first 3 pages, normalised page-1 lead)`` or None."""
    try:
        pages = pdf_backend.page_count(path)
        texts = pdf_backend.page_texts(path, list(range(min(3, pages))))
    except Exception:  # noqa: BLE001
        return None
    cjk = sum(len(_CJK.findall(text)) for text in texts)
    lead = re.sub(r"[\W_]+", "", texts[0]).lower()[:LEAD_CHARS] if texts else ""
    return pages, cjk, lead


def _compare_named(doc: dict[str, Any]) -> bool:
    return all(".compare" in ref["filename"].lower() for ref in doc["upload_refs"])


def _split_translations(
    docs: list[dict[str, Any]], source_root: Path
) -> tuple[
    list[dict[str, Any]],
    list[tuple[dict[str, Any], dict[str, Any], str]],
    list[dict[str, Any]],
]:
    """Drop compare PDFs whose original is in the same KB.

    1. A PDF with more than 200 CJK chars in its first 3 pages is a translation. Its
       original has the same page count, the same normalised first-page lead and fewer than
       50 CJK chars. A translation without an original is kept and tagged ``译本``.
    2. A PDF whose OWUI filename is ``.compare`` is a duplicate when a kept PDF whose name
       is not ``.compare`` has the same page count and lead (CJK count does not matter).
    Returns ``(kept, [(dropped, original, reason)], [kept translations without original])``.
    """
    signatures = {
        doc["sha256"]: _pdf_signature(source_root / doc["source_path"]) for doc in docs if doc["kind"] == "pdf"
    }
    originals: dict[tuple[int, str], dict[str, Any]] = {}
    for doc in docs:
        sig = signatures.get(doc["sha256"])
        if sig and sig[1] < CJK_ORIGINAL_MAX and sig[2]:
            originals.setdefault((sig[0], sig[2]), doc)  # docs are sorted: first name wins
    kept: list[dict[str, Any]] = []
    dropped: list[tuple[dict[str, Any], dict[str, Any], str]] = []
    lonely: list[dict[str, Any]] = []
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
    plain: dict[tuple[int, str], dict[str, Any]] = {}
    for doc in kept:
        sig = signatures.get(doc["sha256"])
        if sig and sig[2] and doc["kind"] == "pdf" and not _compare_named(doc) and TRANSLATION_TAG not in doc["tags"]:
            plain.setdefault((sig[0], sig[2]), doc)
    final: list[dict[str, Any]] = []
    for doc in kept:
        sig = signatures.get(doc["sha256"])
        twin = plain.get((sig[0], sig[2])) if sig and sig[2] and doc["kind"] == "pdf" else None
        if twin is not None and twin is not doc and _compare_named(doc):
            dropped.append((doc, twin, COMPARE_DUPLICATE_REASON))
            continue
        final.append(doc)
    return final, dropped, lonely


def _finish_documents(items: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Dedupe by sha256 (merging refs and tags), then name every document for ``raw/``.

    Returns ``(documents, merge_conflicts)``; a conflict is a merge whose rows disagree on
    tags, discipline or source_kind.
    """
    items = sorted(items, key=lambda item: (item["base_name"], item["sha256"], item["upload_ref"]["file_id"]))
    groups: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        groups.setdefault(item["sha256"], []).append(item)
    docs: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    for members in groups.values():
        first = members[0]
        base_name = first["base_name"]
        if (
            first["kind"] == "pdf"
            and first["name_source"] == "filename"
            and first["source_path"].startswith("staged/")
            and len({member["base_name"] for member in members}) > 1
        ):
            # Several rows share one staged PDF: name it after the PDF, not after one row.
            base_name = f"{PurePosixPath(first['source_path']).stem}.pdf"
        tags = sorted(dict.fromkeys(tag for member in members for tag in member["tags"]))
        kinds = sorted({member["source_kind"] for member in members}, key=lambda k: (_SOURCE_KIND_RANK.get(k, 2), k))
        doc = {
            **first,
            "base_name": base_name,
            "tags": tags,
            "source_kind": kinds[0],
            "upload_refs": [member["upload_ref"] for member in members],
            "_conflicts": [],
        }
        for field, values in (
            ("tags", {tuple(member["tags"]) for member in members}),
            ("discipline", {member["discipline"] for member in members}),
            ("source_kind", {member["source_kind"] for member in members}),
        ):
            if len(values) > 1:
                shown = sorted((list(v) if isinstance(v, tuple) else v) for v in values) if field == "tags" else sorted(
                    values, key=str
                )
                doc["_conflicts"].append({"field": field, "values": shown})
        docs.append(doc)
    shas_by_name: dict[str, set[str]] = {}
    for doc in docs:
        shas_by_name.setdefault(doc["base_name"], set()).add(doc["sha256"])
    out: list[dict[str, Any]] = []
    for doc in docs:
        clash = len(shas_by_name[doc["base_name"]]) > 1
        raw_name = fit_name(doc["base_name"], doc["sha256"], force_hash=clash)
        for conflict in doc["_conflicts"]:
            conflicts.append({"raw_name": raw_name, **conflict})
        out.append(
            {
                "source_path": doc["source_path"],
                "raw_name": raw_name,
                "sha256": doc["sha256"],
                "kind": doc["kind"],
                "upload_refs": sorted(doc["upload_refs"], key=lambda ref: (ref["kb"], ref["file_id"])),
                "tags": doc["tags"],
                "discipline": doc["discipline"],
                "source_kind": doc["source_kind"],
                "name_source": doc["name_source"],
            }
        )
    out.sort(key=lambda doc: (doc["raw_name"], doc["sha256"]))
    names = [doc["raw_name"] for doc in out]
    if len(set(names)) != len(names):
        raise MappingError(f"raw_name collision survived hashing: {sorted(n for n in names if names.count(n) > 1)}")
    return out, conflicts


def render_markdown(plan: dict) -> str:
    lines = ["# KB plan", "", "| KB | display name | purpose | documents | pdf | md | txt |", "|---|---|---|---|---|---|---|"]
    for kb_id, kb in plan["kbs"].items():
        kinds = [sum(1 for d in kb["documents"] if d["kind"] == kind) for kind in ("pdf", "md", "txt")]
        lines.append(
            f"| `{kb_id}` | {kb['display_name']} | {kb['purpose']} | {len(kb['documents'])} | "
            f"{kinds[0]} | {kinds[1]} | {kinds[2]} |"
        )
    total = sum(len(kb["documents"]) for kb in plan["kbs"].values())
    lines += ["", f"Total documents: {total}", ""]
    derived = [(kb_id, d) for kb_id, kb in plan["kbs"].items() for d in kb["documents"] if d.get("name_source") != "filename"]
    lines += [f"## Names derived from the PDF first page ({len(derived)})", ""]
    if derived:
        lines += ["| KB | name_source | raw_name | OWUI filename |", "|---|---|---|---|"]
        for kb_id, doc in derived:
            name = doc["raw_name"].replace("|", "\\|")
            ref = doc["upload_refs"][0]["filename"].replace("|", "\\|")
            lines.append(f"| {kb_id} | {doc['name_source']} | {name} | {ref} |")
    else:
        lines.append("None.")
    lines.append("")
    lines += [f"## Merge conflicts ({len(plan.get('merge_conflicts', []))})", ""]
    if plan.get("merge_conflicts"):
        lines += ["| KB | raw_name | field | values |", "|---|---|---|---|"]
        for item in plan["merge_conflicts"]:
            name = item["raw_name"].replace("|", "\\|")
            lines.append(f"| {item['kb']} | {name} | {item['field']} | {item['values']} |")
    else:
        lines.append("None.")
    lines += ["", f"## Translations kept without an original ({len(plan.get('translations_without_original', []))})", ""]
    if plan.get("translations_without_original"):
        lines += ["| KB | raw_name | sha256 |", "|---|---|---|"]
        for item in plan["translations_without_original"]:
            name = item["raw_name"].replace("|", "\\|")
            lines.append(f"| {item['kb']} | {name} | `{item['sha256'][:16]}` |")
    else:
        lines.append("None.")
    lines.append("")
    for title, key in (("Excluded", "excluded"), ("Unresolved", "unresolved")):
        lines += [f"## {title} ({len(plan[key])})", ""]
        if plan[key]:
            lines += ["| OWUI KB | filename | file_id | reason |", "|---|---|---|---|"]
            for item in plan[key]:
                name = item["filename"].replace("|", "\\|")
                lines.append(f"| {item['kb']} | {name} | `{item['file_id']}` | {item['reason']} |")
        else:
            lines.append("None.")
        lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the migrated-KB plan.")
    parser.add_argument("--inventory", type=Path, required=True)
    parser.add_argument("--staging-map", type=Path, required=True)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--mapping", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True, help="kb_plan.json to write (kb_plan.md goes beside it)")
    args = parser.parse_args(argv)
    try:
        plan = build_plan(args.inventory, args.staging_map, args.source_root, args.mapping, args.out)
    except (MappingError, StagingMapError) as exc:
        print(f"mapping error: {exc}", file=sys.stderr)
        return 2
    for kb_id, kb in plan["kbs"].items():
        print(f"{kb_id}: {len(kb['documents'])} documents")
    print(f"excluded: {len(plan['excluded'])}, unresolved: {len(plan['unresolved'])}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    finally:
        pdf_backend.shutdown()
