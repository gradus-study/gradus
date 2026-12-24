"""Offline dry run of the incremental ingest decisions before OCR.

For each upload it prints what the runner's pass 0 and pass 0b would decide, in the
runner's order: ``excluded`` / ``deferred``, ``duplicate_of`` (content already in the
target KB), ``work-cache hit`` (``--work-root``), ``parse-cache hit`` (active signature,
manifest sha and page count checked), ``adoptable`` (a complete paid book under an
``--adopt-dir``, page count equal to the PDF's), else ``needs OCR`` -- with page counts.  Every
fact is printed for every upload, not only the deciding one, plus whether the staged PDF exists
and whether ``<work-root>/<sha16>`` is a stale directory (no ``ocr_pages.json``).

Read-only and offline: no engine, no network, no LLM; KBs, the parse cache, the queue file and
the adopt directories are only read.  The only write is a temporary directory for the adoption
gate check (vendor payload JSON, removed at exit) under ``--tmp-dir``, which is required and must
not be under ``/tmp``.  No book text is printed: names, sha256 prefixes, page counts and the
translation reason strings only.

Usage (from the DT checkout)::

    python scripts/ocr_incremental_dryrun.py --tmp-dir ../.dryrun_tmp \\
        --kb-base data/knowledge_bases --parse-cache-root data/parse_cache \\
        --work-root <runtime state>/ocr_incremental/work \\
        --adopt-dir <runtime state>/ocr_incremental/work/.work \\
        --adopt-dir <directory with finished OCR results> \\
        --upload "my_papers=../upload/Some paper.pdf"     # repeatable

Upload sources (combinable): ``--upload KB=PDF``; ``--uploads-json FILE`` with
``[{"kb": ..., "pdf": ...}, ...]``; ``--staged-from-queue queue.json`` builds the uploads from the
queue rows (states ``queued`` / ``ocr_running``, or every row with ``--all-states``) exactly as the
runner does: staged path, raw name, upload filenames, ``base_dir`` / ``kb_ref``, ``replaces``.
``--signature`` overrides the active parse-cache signature (default: the ``ovisocr`` cache-only
engine's current signature, the one ``import_cache`` uses).  ``--json`` prints one JSON object per
upload.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from deeptutor.services.rag.upload_refs import UploadRefs  # noqa: E402

RUNNING_STATES = ("queued", "ocr_running")


@dataclass
class Item:
    kb: str
    kb_base: Path
    pdf: Path
    name: str
    filenames: tuple[str, ...]
    file_id: str
    replaces: str | None = None
    replaces_name: str | None = None
    facts: dict = field(default_factory=dict)


def _from_args(args: argparse.Namespace) -> list[Item]:
    items: list[Item] = []
    pairs: list[tuple[str, Path]] = []
    for value in args.upload or []:
        kb, sep, pdf = value.partition("=")
        if not sep or not kb or not pdf:
            raise SystemExit(f"--upload needs KB=PDF, got {value!r}")
        pairs.append((kb, Path(pdf)))
    if args.uploads_json:
        for row in json.loads(Path(args.uploads_json).read_text(encoding="utf-8")):
            pairs.append((str(row["kb"]), Path(row["pdf"])))
    for index, (kb, pdf) in enumerate(pairs):
        items.append(Item(kb, args.kb_base, pdf, pdf.name, (pdf.name,), f"dry-{index}"))
    if args.staged_from_queue:
        data = json.loads(Path(args.staged_from_queue).read_text(encoding="utf-8"))
        for row in data.get("files") or []:
            if not args.all_states and row.get("state") not in RUNNING_STATES:
                continue
            names = tuple(
                str(r["filename"])
                for r in UploadRefs.read(row, where=f"queue row {row.get('file_id')}")
                if r.get("filename")
            )
            items.append(Item(
                kb=str(row.get("kb_ref") or row.get("kb_name")),
                kb_base=Path(row.get("base_dir") or args.kb_base),
                pdf=Path(str(row.get("staged_path") or "")),
                name=str(row.get("name") or ""),
                filenames=names,
                file_id=str(row.get("file_id")),
                replaces=row.get("replaces"),
                replaces_name=row.get("replaces_name"),
            ))
    return items


def _signature(explicit: str | None) -> str | None:
    if explicit:
        return explicit
    try:
        from scripts import import_ocr_cache

        return import_ocr_cache._engine_signature("ovisocr")[0]
    except Exception as exc:  # noqa: BLE001 - report and run without the parse-cache check
        print(f"warning: no active signature ({type(exc).__name__}); parse-cache check off", file=sys.stderr)
        return None


def _adoptable(adopt_dirs: list[Path], tmp_parent: Path) -> dict[str, dict]:
    """``{sha: {"pages", "parts", "gate", "dir"}}`` of the books under the adopt directories."""
    from deeptutor.services.ocr_incremental.adopt import _gate, assemble, scan_parts

    out: dict[str, dict] = {}
    for adopt_dir in adopt_dirs:
        for sha, parts in sorted(scan_parts(adopt_dir).items()):
            if sha in out and out[sha]["gate"] == "ok":
                continue
            item = assemble(sha, parts)
            info = {"dir": str(adopt_dir), "parts": sorted(parts)}
            if item is None:
                out[sha] = {**info, "pages": None, "gate": "incomplete (a part is missing or unreadable)"}
                continue
            with tempfile.TemporaryDirectory(prefix="dryrun-gate-", dir=tmp_parent) as tmp:
                try:
                    issues = _gate(item, Path(tmp))
                except (OSError, ValueError) as exc:
                    issues = [f"{type(exc).__name__}"]
            out[sha] = {**info, "pages": item.page_count, "gate": "ok" if not issues else "; ".join(issues[:3])}
    return out


def _check_tmp(path: Path) -> Path:
    resolved = path.expanduser().resolve()
    if resolved == Path("/tmp") or Path("/tmp") in resolved.parents:
        raise SystemExit("--tmp-dir must be on disk, not under /tmp")
    resolved.mkdir(parents=True, exist_ok=True)
    return resolved


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--tmp-dir", required=True, type=Path, help="parent of the temporary gate-check dir (not /tmp)")
    parser.add_argument("--kb-base", required=True, type=Path, help="directory holding the KB directories")
    parser.add_argument("--upload", action="append", help="KB=PDF (repeatable)")
    parser.add_argument("--uploads-json", help='JSON list of {"kb": ..., "pdf": ...}')
    parser.add_argument("--staged-from-queue", type=Path, help="queue.json: uploads from its rows")
    parser.add_argument("--all-states", action="store_true", help="with --staged-from-queue: every row")
    parser.add_argument("--parse-cache-root", type=Path, help="parse cache root (e.g. data/parse_cache)")
    parser.add_argument("--signature", help="active parse-cache signature (default: computed)")
    parser.add_argument("--adopt-dir", action="append", type=Path, default=[],
                        help="directory with left-over paid ocr_serving books (repeatable)")
    parser.add_argument("--work-root", type=Path, help="the runner's OCR work root (optional)")
    parser.add_argument("--json", action="store_true", help="one JSON object per upload")
    args = parser.parse_args(argv)
    tmp_parent = _check_tmp(args.tmp_dir)

    from deeptutor.services.ocr_incremental.ingest import safe_raw_name
    from deeptutor.services.ocr_incremental.kb_hashes import kb_content_hashes, stream_sha256
    from deeptutor.services.ocr_incremental.runner import find_parse_cache_entry
    from deeptutor.services.ocr_incremental.split import page_count
    from deeptutor.services.ocr_incremental.translations import Upload, decide_batch

    items = _from_args(args)
    if not items:
        parser.error("no upload given (--upload, --uploads-json or --staged-from-queue)")
    signature = _signature(args.signature) if args.parse_cache_root else None
    adoptable = _adoptable(list(args.adopt_dir), tmp_parent)

    uploads: list[Upload] = []
    for item in items:
        facts = item.facts
        facts.update({"kb": item.kb, "pdf": item.name or item.pdf.name, "staged_exists": item.pdf.is_file()})
        if item.replaces:
            facts["replaces"] = item.replaces_name or item.replaces
        if not facts["staged_exists"]:
            facts["decision"] = "staged PDF is missing"
            continue
        try:
            raw_name = safe_raw_name(item.name or item.pdf.name)
        except ValueError:
            facts["decision"] = "invalid raw name"
            continue
        facts["sha256"] = stream_sha256(item.pdf)
        facts["pages"] = page_count(item.pdf)
        replaces = None
        if item.replaces:
            try:
                replaces = safe_raw_name(item.replaces_name or "")
            except ValueError:
                replaces = None
        uploads.append(Upload(
            file_id=item.file_id, kb_base=item.kb_base, kb_id=item.kb, raw_name=raw_name,
            sha256=facts["sha256"], source_pdf=item.pdf, filenames=item.filenames or (raw_name,), replaces=replaces,
        ))
    decisions = decide_batch(uploads) if uploads else {}
    # the runner's replacement skip: a raw name a replacement of this batch removes or rewrites
    replaced: dict[tuple[str, str, str], set[str]] = {}
    for item in items:
        if not item.replaces:
            continue
        for name in {item.name, item.replaces_name}:
            try:
                key = (str(item.kb_base), item.kb, safe_raw_name(name or ""))
            except ValueError:
                continue
            replaced.setdefault(key, set()).add(item.file_id)
    hashes: dict[tuple[str, str], dict[str, str]] = {}
    for item in items:
        facts = item.facts
        if "sha256" not in facts:
            continue
        sha, kb_key = facts["sha256"], (str(item.kb_base), item.kb)
        if kb_key not in hashes:
            hashes[kb_key] = kb_content_hashes(item.kb_base / item.kb)
        verdict = decisions.get(item.file_id)
        facts["d180"] = {
            "action": getattr(verdict, "action", "keep"), "reason": getattr(verdict, "reason", None),
            "basis": getattr(verdict, "basis", ""), "original": getattr(verdict, "original", None),
            "tags": list(getattr(verdict, "tags", ()) or ()),
        }
        same = sorted(name for name, value in hashes[kb_key].items() if value == sha)
        skip = bool(item.replaces) or any(replaced.get((*kb_key, n), set()) - {item.file_id} for n in same)
        facts["duplicate_of"] = same[0] if same and not skip else None
        if same and skip:
            facts["duplicate_skipped_for_replacement"] = same[0]
        book = args.work_root / sha[:16] if args.work_root else None
        facts["work_cache_hit"] = bool(book and (book / "ocr_pages.json").is_file())
        facts["work_cache_stale_dir"] = bool(book and book.exists() and not facts["work_cache_hit"])
        entry = None
        if args.parse_cache_root and signature:
            entry = find_parse_cache_entry(args.parse_cache_root, sha, signature, pages=facts["pages"])
        facts["parse_cache_hit"] = entry is not None
        paid = adoptable.get(sha)
        facts["adoptable"] = bool(paid and paid["gate"] == "ok" and paid["pages"] == facts["pages"])
        facts["adopt_book"] = paid
        if facts["d180"]["action"] == "excluded":
            facts["decision"] = "excluded" if facts["d180"]["basis"] != "batch" else "deferred"
        elif facts["duplicate_of"]:
            facts["decision"] = "duplicate_of"
        elif facts["work_cache_hit"]:
            facts["decision"] = "work-cache hit"
        elif facts["parse_cache_hit"]:
            facts["decision"] = "parse-cache hit"
        elif facts["adoptable"]:
            facts["decision"] = "adoptable"
        else:
            facts["decision"] = "needs OCR"
    print(f"kb_base={args.kb_base} parse_cache_root={args.parse_cache_root} signature={signature} "
          f"adopt_dirs={[str(d) for d in args.adopt_dir]} adoptable_books={len(adoptable)}")
    ocr_pages = 0
    for item in items:
        row = item.facts
        if args.json:
            print(json.dumps(row, ensure_ascii=False))
        elif "sha256" not in row:
            print(f"- [{row['kb']}] {row['pdf']}: {row['decision']} (staged_exists={row['staged_exists']})")
        else:
            d = row["d180"]
            line = (f"- [{row['kb']}] {row['pdf']}: {row['decision']}  sha={row['sha256'][:16]} pages={row['pages']}"
                    f" staged_exists={row['staged_exists']}")
            if row.get("replaces"):
                line += f" replaces={row['replaces']}"
            line += f"\n    d180={d['action']}"
            if d["action"] == "excluded":
                line += f" ({d['reason']}; basis={d['basis']}; original={d['original']})"
            if d["tags"]:
                line += f" tags={d['tags']}"
            line += (f"\n    duplicate_of={row['duplicate_of']} work_cache_hit={row['work_cache_hit']} "
                     f"work_cache_stale_dir={row['work_cache_stale_dir']} parse_cache_hit={row['parse_cache_hit']} "
                     f"adoptable={row['adoptable']}")
            if row.get("duplicate_skipped_for_replacement"):
                line += f" (duplicate of {row['duplicate_skipped_for_replacement']} skipped: replacement)"
            if row["adopt_book"]:
                b = row["adopt_book"]
                line += f" (book pages={b['pages']}, parts={b['parts']}, gate={b['gate']})"
            print(line)
        if row.get("decision") == "needs OCR":
            ocr_pages += int(row.get("pages") or 0)
    print(f"total: uploads={len(items)} needs_ocr_pages={ocr_pages}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
