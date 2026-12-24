#!/usr/bin/env python3
# MIT-licensed project file (not derived from DeepTutor sources).
"""Merge candidates and cached lookup records into ``book_meta`` (offline).

    book_meta_merge.py --candidates book_meta_candidates.json --lookup-result lookup_result.json
                       --cache lookup.sqlite --out DIR [--overrides overrides.json]

Reads the candidates, the per-document lookup result and the lookup cache (read-only
use: records are never rewritten). Makes no network request and builds no HTTP client.
Writes ``DIR/book_meta.json`` (top key ``documents``), ``DIR/review_queue.json``
(``{"generated_at", "items"}``, documents that still have review reasons) and
``DIR/merge_report.md``. Exit codes: 0 ok; 2 bad input or an unusable cache.
"""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Any

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from deeptutor.services.rag.book_meta_lookup import CacheError, LookupCache
from deeptutor.services.rag.book_meta_merge import (
    ALL_KEYS,
    apply_overrides_checked,
    classify_duplicate_groups,
    disambiguate_labels,
    merge_document,
    records_for,
)


def _load(path: Path, what: str) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"cannot read {what}: {exc}") from exc


def build_report(
    docs: list[dict[str, Any]], queue: list[dict[str, Any]], dup_groups: list[list[str]] | None = None, warnings: int = 0
) -> str:
    kinds = Counter(d["kind"] for d in docs)
    lines = ["# BOOK-META 阶段 C 合并报告", "", f"文档 {len(docs)} 份（{dict(kinds)}），复核队列 {len(queue)} 份。离线，无网络。", ""]
    lines += ["## 各字段来源计数", ""]
    for f in ALL_KEYS:
        c = Counter((d["fields"][f]["source"] or "none") for d in docs)
        lines.append(f"- {f}: {dict(sorted(c.items()))}")
    lines += ["", "## 匹配决定（accept / review / reject；无匹配为 none）", ""]
    for kind in sorted(kinds):
        c = Counter(((d.get("match") or {}).get("decision") or "none") for d in docs if d["kind"] == kind)
        lines.append(f"- {kind}: {dict(sorted(c.items()))}")
    reasons = Counter(r for d in docs for r in d["review"])
    lines += ["", "## 复核原因", ""]
    lines += [f"- {k}: {v}" for k, v in sorted(reasons.items())] or ["无。"]
    dup_groups = dup_groups or []
    same_id, collisions = classify_duplicate_groups(docs, dup_groups)
    fmt = lambda g: f"- {len(g)} 份：{' | '.join(p[-40:] for p in g[:4])}"  # noqa: E731
    lines += ["", "## 重复文件（同 DOI/ISBN/sha256，标签相同可接受）", ""]
    lines += [fmt(g) for g in same_id[:50]] or ["无。"]
    lines += ["", "## 标签冲突（已按版次、年份、卷号区分后仍重复，非同一标识符）", ""]
    lines += [fmt(g) for g in collisions[:50]] or ["无。"]
    lines += ["", f"重复文件组：{len(same_id)}；剩余标签冲突组：{len(collisions)}；覆盖项警告：{warnings}。"]
    lines += ["", f"复核队列：{len(queue)} 份。其中含 no_bibliographic_source 的为无 CIP 且无已接受 Open Library 记录的书。", ""]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--candidates", required=True, type=Path)
    ap.add_argument("--lookup-result", required=True, type=Path)
    ap.add_argument("--cache", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--overrides", type=Path, action="append", default=None,
                    help="overrides JSON (repeatable; later files win), keyed by sha256 or source_path")
    args = ap.parse_args(argv)

    try:
        cands = _load(args.candidates, "candidates")
        lookup = _load(args.lookup_result, "lookup result")
        overrides_list = [_load(p, "overrides") for p in (args.overrides or [])]
    except SystemExit as exc:
        print(exc, file=sys.stderr)
        return 2
    if not isinstance(cands, dict) or not isinstance(cands.get("documents"), list):
        print("invalid candidates: expected an object with a 'documents' list", file=sys.stderr)
        return 2
    if not all(isinstance(o, dict) for o in overrides_list):
        print("invalid overrides: expected an object keyed by sha256 or source_path", file=sys.stderr)
        return 2
    overrides: dict[str, dict[str, Any]] = {}
    for o in overrides_list:  # later files win, field by field
        for key, val in o.items():
            if isinstance(val, dict):
                overrides.setdefault(key, {}).update(val)
    per_by_path = {
        p.get("source_path"): p for p in (lookup.get("per_document") if isinstance(lookup, dict) else None) or []
        if isinstance(p, dict)
    }
    if not args.cache.is_file():
        print(f"lookup cache not found: {args.cache}", file=sys.stderr)
        return 2
    try:
        with LookupCache(args.cache) as cache:
            merged = []
            for doc in cands["documents"]:
                if not isinstance(doc, dict):
                    continue
                ol, cr = records_for(doc, per_by_path.get(doc.get("source_path")), cache)
                merged.append(merge_document(doc, ol_record=ol, cr_record=cr))
    except CacheError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    warnings = 0
    if overrides:
        merged, warnings = apply_overrides_checked(merged, overrides)
    dup_groups = disambiguate_labels(merged)
    queue = [d for d in merged if d["review"]]
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "book_meta.json").write_text(
        json.dumps({"schema": "book_meta", "version": 1, "stage": "C", "generated_at": now, "documents": merged},
                   ensure_ascii=False, indent=1),
        encoding="utf-8",
    )
    (args.out / "review_queue.json").write_text(
        json.dumps({"generated_at": now, "items": queue}, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    (args.out / "merge_report.md").write_text(build_report(merged, queue, dup_groups, warnings), encoding="utf-8")
    print(f"{len(merged)} documents, review queue {len(queue)}, duplicate label groups {len(dup_groups)}, "
          f"override warnings {warnings} -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
