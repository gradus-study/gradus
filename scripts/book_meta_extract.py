#!/usr/bin/env python3
# MIT-licensed project file (not derived from DeepTutor sources).
"""Offline bibliographic candidate extraction.

    book_meta_extract.py --plan kb_plan.json --out DIR --source-root DIR [--source-root DIR ...]
                         --ocr-cache DIR [--kb NAME] [--front 25] [--back 8]

No network and no LLM. This script is an I/O adapter: it reads page text (pdf_backend) and, when
present, the structured-OCR pages from the parse cache
(``<cache>/<sha[:2]>/<sha[:16]>/<signature>/ocr_pages.json``, keyed by the plan's ``sha256``;
the cheapest offline OCR source, no tm_blocks conversion or FTS store needed), then calls
``deeptutor.services.rag.book_meta.extract_candidates`` for every document. Notes get only a
cleaned file-name label; papers get no ISBN or CIP work.

Writes ``book_meta_candidates.json`` (top key ``documents``) and ``coverage.md`` under ``--out``.
Only short bibliographic fields are written (each string capped at 200 characters); never body text.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import sys
import time
from typing import Any

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from deeptutor.services.rag import book_meta as bm
from deeptutor.utils import pdf_backend

TEXT_PAGE_CHARS = 4000  # md/txt files are cut into pseudo pages of this size


def _resolve(source_path: str, roots: list[Path]) -> Path | None:
    p = Path(source_path)
    if p.is_absolute():
        return p if p.exists() else None
    for r in roots:
        if (r / p).exists():
            return r / p
    return None


def _read_pdf(path: Path, front: int, back: int) -> tuple[list[str], dict[str, Any], str | None]:
    """Index-aligned page texts (only the front/back pages are filled) and PDF metadata."""
    try:
        n = pdf_backend.page_count(path)
    except Exception as exc:  # noqa: BLE001
        return [], {}, f"open failed: {type(exc).__name__}"
    err: str | None = None
    try:
        meta = pdf_backend.metadata(path)
        pages = [""] * n
        f, b = bm._page_ranges(n, front, back)
        for i in f + b:
            try:
                pages[i] = pdf_backend.page_text(path, i)
            except Exception as exc:  # noqa: BLE001
                err = f"page read failed: {type(exc).__name__}"
        return pages, meta, err
    except Exception as exc:  # noqa: BLE001
        return [], {}, f"read failed: {type(exc).__name__}"


def _find_ocr_pages(cache_root: Path | None, sha: str) -> Path | None:
    if cache_root is None or not sha or len(sha) < 16:
        return None
    d = cache_root / sha[:2] / sha[:16]
    if not d.is_dir():
        return None
    cands = sorted(d.glob("*/ocr_pages.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    return cands[0] if cands else None


def _load_ocr(path: Path) -> list[list[dict[str, Any]]] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    pages = data.get("pages") if isinstance(data, dict) else None
    if not isinstance(pages, list):
        return None
    return [(p.get("elements") or []) if isinstance(p, dict) else [] for p in pages]


def process_doc(
    doc: dict[str, Any], kb: str, roots: list[Path], ocr_cache: Path | None, front: int, back: int
) -> dict[str, Any]:
    sp = str(doc.get("source_path") or "")
    raw_name = str(doc.get("raw_name") or Path(sp).name)
    kind, sub = bm.classify_document_detail({**doc, "raw_name": raw_name})
    entry: dict[str, Any] = {
        "source_path": sp,
        "kb": kb,
        "kind": kind,
        "subkind": sub,
        "source_kind": doc.get("source_kind"),
        "discipline": doc.get("discipline"),
        "sha256": doc.get("sha256"),
        "raw_name": raw_name,
    }
    try:
        text_pages: list[str] | None = None
        meta: dict[str, Any] = {}
        ocr_pages = None
        err: str | None = None
        path: Path | None = None
        if kind != "note":
            path = _resolve(sp, roots)
            entry["resolved"] = path is not None
            if path is None:
                err = "source file not found"
            else:
                suffix = path.suffix.lower()
                if suffix == ".pdf":
                    text_pages, meta, err = _read_pdf(path, front, back)
                    op = _find_ocr_pages(ocr_cache, str(doc.get("sha256") or ""))
                    entry["ocr_available"] = op is not None
                    if op is not None:
                        ocr_pages = _load_ocr(op)
                elif suffix in (".md", ".txt"):
                    txt = path.read_text(encoding="utf-8", errors="replace")
                    text_pages = [txt[i : i + TEXT_PAGE_CHARS] for i in range(0, len(txt), TEXT_PAGE_CHARS)] or [""]
                else:
                    err = f"unsupported type {suffix}"
        res = bm.extract_candidates(
            kind=kind,
            raw_name=raw_name,
            text_pages=text_pages,
            ocr_pages=ocr_pages,
            pdf_meta=meta,
            front=front,
            back=back,
        )
        entry.update(res)
        if err:
            entry["error"] = err
    except Exception as exc:  # noqa: BLE001 - one bad document must not stop the run
        entry["error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
        entry.setdefault("candidates", {})
        entry.setdefault("review", [])
        entry["review"].append("processing_error")
    return entry


def _fmt_table(rows: list[list[Any]], header: list[str]) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(str(x) for x in r) + " |" for r in rows]
    return "\n".join(lines)


def build_coverage(docs: list[dict[str, Any]], elapsed: float) -> str:
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for d in docs:
        label = d["kind"] + (f"/{d['subkind']}" if d.get("subkind") else "")
        groups[(d["kb"], d["kind"], label)].append(d)
    rows = []
    for (kb, kind, label), ds in sorted(groups.items()):
        r: Counter[str] = Counter()
        r["n"] = len(ds)
        if kind != "note":
            for d in ds:
                c = d.get("candidates", {})
                isb = c.get("isbn") or []
                if kind != "paper":
                    if any(x["keyword"] and x["page"] is not None for x in isb):
                        r["kw"] += 1
                    elif any(x["page"] is not None for x in isb):
                        r["bare"] += 1
                    elif isb:
                        r["fn"] += 1
                    else:
                        r["none"] += 1
                    r["primary"] += bool(d.get("isbn_primary"))
                    r["cip"] += bool(c.get("cip"))
                r["doi"] += bool(d.get("doi_primary"))
                r["title"] += bool(c.get("pdf_title"))
                r["ocr_title"] += bool(c.get("ocr_title"))
                r["empty"] += bool(d.get("text_layer_empty"))
                r["ocr"] += bool(d.get("ocr_assisted"))
                r["review"] += bool(d.get("review"))
                r["missing"] += d.get("resolved") is False
        na = "-" if kind in ("paper", "note") else None
        rows.append(
            [kb, label, r["n"], na or r["kw"], na or r["bare"], na or r["fn"], na or r["none"], na or r["primary"],
             na or r["cip"], r["doi"], r["title"], r["ocr_title"], r["empty"], r["ocr"], r["review"], r["missing"]]
        )
    hdr = ["KB", "kind", "n", "ISBN keyword", "ISBN bare only", "ISBN filename only", "ISBN none", "primary selected",
           "CIP", "DOI primary", "PDF title", "OCR title", "text layer empty", "OCR-assisted", "review", "file missing"]
    sel = Counter(d.get("isbn_selection_reason", "").split(":")[0] for d in docs if d["kind"] in ("book", "manual", "other"))
    reviews = [d for d in docs if d.get("review")]
    rev_counts = Counter(x for d in reviews for x in d["review"])
    lines = [
        "# BOOK-META 阶段 A 覆盖率报告",
        "",
        f"文档 {len(docs)} 份，运行 {elapsed:.1f} 秒。离线，无网络。笔记（note）不做 ISBN、CIP、DOI；论文（paper）不做 ISBN、CIP。",
        "",
        "## 覆盖（按 KB 与类别）",
        "",
        "ISBN 列互斥：keyword = 文字层或 OCR 中有关键字的有效号；bare only = 仅无关键字的有效 978/979 号；"
        "filename only = 仅来自文件名；none = 无。primary selected = 选出主 ISBN 的本数。"
        "OCR-assisted = 靠 OCR 文本新增了 ISBN、CIP 或 DOI。review = 需人工复核。",
        "",
        _fmt_table(rows, hdr),
        "",
        "## 主 ISBN 选择与复核",
        "",
        f"- 选择原因计数：{dict(sel)}",
        f"- 主 ISBN 已选出：{sum(1 for d in docs if d.get('isbn_primary'))} 份",
        f"- 复核原因计数：{dict(rev_counts)}",
        f"- 复核队列：{len(reviews)} 份",
        "",
        "## 无 ISBN 的书（kind=book）",
        "",
    ]
    none_docs = [d for d in docs if d["kind"] == "book" and not d.get("candidates", {}).get("isbn")]
    if not none_docs:
        lines.append("无。")
    for d in sorted(none_docs, key=lambda x: (x["kb"], x["source_path"])):
        flag = "无文字层" if d.get("text_layer_empty") else "有文字层"
        ocr = "有 OCR" if d.get("ocr_available") else "无 OCR 缓存"
        lines.append(f"- [{d['kb']}] {d['raw_name'][:120]}（{flag}，{ocr}）")
    lines += ["", "## 复核队列", ""]
    for d in sorted(reviews, key=lambda x: (x["kb"], x["source_path"])):
        lines.append(f"- [{d['kb']}/{d['kind']}] {d['raw_name'][:100]}: {', '.join(d['review'])}")
    if not reviews:
        lines.append("无。")
    other = [d for d in docs if d["kind"] == "other"]
    lines += ["", "## 类别为 other 的文件", ""]
    lines += [f"- [{d['kb']}/{d.get('subkind') or '-'}] {d['raw_name'][:120]}" for d in other] or ["无。"]
    errs = [d for d in docs if d.get("error")]
    lines += ["", "## 读取问题", ""]
    lines += [f"- [{d['kb']}] {d['raw_name'][:100]}: {d['error']}" for d in errs] or ["无。"]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--plan", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--kb", default=None, help="only this KB name")
    ap.add_argument(
        "--source-root",
        action="append",
        required=True,
        type=Path,
        help="directory that a relative source_path starts from; repeat for more than one",
    )
    ap.add_argument(
        "--ocr-cache",
        required=True,
        type=Path,
        help="parse cache with ocr_pages.json files; without a match only the PDF text is read",
    )
    ap.add_argument("--front", type=int, default=25)
    ap.add_argument("--back", type=int, default=8)
    args = ap.parse_args(argv)

    if not args.plan.is_file():
        print(f"plan not found: {args.plan}", file=sys.stderr)
        return 2
    try:
        plan = json.loads(args.plan.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"invalid plan: {exc}", file=sys.stderr)
        return 2
    kbs = plan.get("kbs") if isinstance(plan, dict) else None
    if not isinstance(kbs, dict) or not all(isinstance(v, dict) for v in kbs.values()):
        print("invalid plan: expected an object with a 'kbs' object of KB objects", file=sys.stderr)
        return 2
    if args.kb and args.kb not in kbs:
        print(f"kb not in plan: {args.kb}", file=sys.stderr)
        return 2
    roots = args.source_root
    ocr_cache = args.ocr_cache if args.ocr_cache.is_dir() else None

    t0 = time.time()
    docs: list[dict[str, Any]] = []
    for kb, spec in kbs.items():
        if args.kb and kb != args.kb:
            continue
        for d in spec.get("documents") or []:
            if not isinstance(d, dict):
                continue
            d = {**d, "source_kind": d.get("source_kind") or spec.get("purpose")}
            docs.append(process_doc(d, kb, roots, ocr_cache, args.front, args.back))
    elapsed = time.time() - t0

    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "book_meta_candidates.json").write_text(
        json.dumps({"schema": "book_meta_candidates", "version": 2, "stage": "A", "documents": docs}, ensure_ascii=False, indent=1),
        encoding="utf-8",
    )
    (args.out / "coverage.md").write_text(build_coverage(docs, elapsed), encoding="utf-8")
    print(f"{len(docs)} documents in {elapsed:.1f}s -> {args.out}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        pdf_backend.shutdown()
