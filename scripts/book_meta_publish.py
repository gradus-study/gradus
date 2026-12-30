#!/usr/bin/env python3
# MIT-licensed project file (not derived from DeepTutor sources).
"""Publish merged bibliographic records into each KB's doc_meta.json.

    book_meta_publish.py --book-meta book_meta.json --plan kb_plan.json --kb-root DIR [--dry-run]

Matches every merged document to a doc_meta entry (sha256 / source_path -> kb_plan -> upload file id,
else exact file name) and writes its compact ``bib`` record (first write backs the file up as
``doc_meta.json.bak-book-meta``; the write is atomic and idempotent; no entry is ever created).
``--dry-run`` writes nothing. Offline. Exit codes: 0 ok; 2 unreadable or invalid input.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from deeptutor.services.rag.book_meta_publish import DOC_META_NAME, match_documents, publish


def _load(path: Path, what: str) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"cannot read {what}: {exc}") from exc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--book-meta", required=True, type=Path)
    ap.add_argument("--plan", required=True, type=Path)
    ap.add_argument("--kb-root", required=True, type=Path)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    try:
        book_meta = _load(args.book_meta, "book_meta")
        plan = _load(args.plan, "plan")
    except SystemExit as exc:
        print(exc, file=sys.stderr)
        return 2
    docs = book_meta.get("documents") if isinstance(book_meta, dict) else None
    kbs = plan.get("kbs") if isinstance(plan, dict) else None
    if not isinstance(docs, list) or not isinstance(kbs, dict):
        print("invalid input: book_meta needs 'documents', plan needs 'kbs'", file=sys.stderr)
        return 2
    plan_docs = [
        {**d, "kb": kb}
        for kb, spec in kbs.items()
        if isinstance(spec, dict)
        for d in (spec.get("documents") or [])
        if isinstance(d, dict)
    ]
    if not args.kb_root.is_dir():
        print(f"--kb-root is not a directory: {args.kb_root}", file=sys.stderr)
        return 2
    doc_meta: dict[str, dict[str, Any]] = {}
    if args.kb_root.is_dir():
        from deeptutor.knowledge.document_registry import document_registry

        for child in sorted(args.kb_root.iterdir()):
            f = child / DOC_META_NAME
            if f.is_file():
                try:
                    data = json.loads(f.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    print(f"cannot read {f}", file=sys.stderr)
                    return 2
                if isinstance(data, dict):
                    paths = document_registry(child / "metadata.json")
                    doc_meta[child.name] = {
                        document_id: {**entry, "path": paths[document_id]["path"]}
                        for document_id, entry in data.items()
                        if document_id in paths and isinstance(entry, dict)
                    }
    if not doc_meta and docs:
        print(f"no {DOC_META_NAME} found under --kb-root {args.kb_root}", file=sys.stderr)
        return 2
    matches, unmatched = match_documents(
        [d for d in docs if isinstance(d, dict)], plan_docs, doc_meta
    )
    report = publish(args.kb_root, matches, dry_run=args.dry_run)
    reasons: dict[str, int] = {}
    for u in unmatched:
        reasons[u["reason"]] = reasons.get(u["reason"], 0) + 1
    mode = "dry run (nothing written)" if args.dry_run else "published"
    print(
        f"{mode}: matched {report['matched']}, unmatched {len(unmatched)}, written {report['written']}"
    )
    print(
        f"unchanged {report['unchanged']}, would_write {report['would_write']}, multi_match {report['multi_match']}, "
        f"missing_entries {report['missing_entries']}, missing_files {report['missing_files']}"
    )
    print(f"unmatched reasons: {json.dumps(reasons, ensure_ascii=False)}")
    for u in unmatched[:200]:
        print(f"  unmatched [{u['reason']}] {u['kb']} {u['source_path']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
