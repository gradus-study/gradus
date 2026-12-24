# MIT-licensed project file (not derived from DeepTutor sources).
"""``python -m scripts.rescan.vendors``.

  gate OCR_PAGES.json [--entry-dir DIR] [--page-count N] [--lenient] [--json]
        exit 0 clean, 1 with errors, 2 unreadable file or bad arguments
  convert paddle --result JOB.jsonl [--page-map 0,1,..] [--pdf SRC.pdf] [--out DIR]
  convert mineru --result-dir DIR [--page-map 0,1,..] [--out DIR]
        dry run by default (prints the element count of every page); with --out it writes ONLY there:
        <out>/ocr_pages.json (version 2) and <out>/raw/vendor/pNNNN.<engine>.json.
No network, no keys. The OvisOCR3 converter lives in the OCR repository.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from typing import Any

from deeptutor.services.rag.tm_blocks.consistency import ConsistencyGate

from .archive import VendorArchive
from .base import ConvertedPage, VendorConverter
from .mineru import MinerUVlmConverter
from .paddle import PaddleVlConverter


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Any:  # argparse already exits 2
        self.print_usage(sys.stderr)
        self.exit(2, f"{self.prog}: error: {message}\n")


def _build() -> argparse.ArgumentParser:
    parser = _Parser(prog="python -m scripts.rescan.vendors")
    sub = parser.add_subparsers(dest="command", required=True)
    gate = sub.add_parser("gate", help="run the consistency gate over an ocr_pages file")
    gate.add_argument("ocr_pages", type=Path)
    gate.add_argument("--entry-dir", type=Path)
    gate.add_argument("--page-count", type=int)
    gate.add_argument("--lenient", action="store_true")
    gate.add_argument("--json", action="store_true")
    convert = sub.add_parser("convert", help="convert a vendor result (dry run unless --out)")
    kinds = convert.add_subparsers(dest="vendor", required=True)
    paddle = kinds.add_parser("paddle")
    paddle.add_argument("--result", type=Path, required=True)
    paddle.add_argument("--pdf", type=Path)
    mineru = kinds.add_parser("mineru")
    mineru.add_argument("--result-dir", type=Path, required=True)
    for each in (paddle, mineru):
        each.add_argument("--page-map", help="comma separated book page of each job page (default 0,1,..)")
        each.add_argument("--out", type=Path)
    backfill = sub.add_parser("backfill", help="archive stock fallback-page vendor files and point cache pages at them")
    backfill.add_argument("--manifest", type=Path, required=True)
    backfill.add_argument("--cache-root", type=Path, required=True)
    backfill.add_argument("--work-root", type=Path, required=True)
    backfill.add_argument("--backup-root", type=Path, required=True)
    backfill.add_argument("--utc-date", help="backup directory date YYYY-MM-DD (default: today, UTC)")
    backfill.add_argument("--apply", action="store_true", help="write (default is a dry run)")
    backfill.add_argument("--inventory", action="store_true", help="also write BACKUP/mig13b2_<date>/inventory.json")
    backfill.add_argument("--json", action="store_true")
    return parser


def _gate(args: argparse.Namespace) -> int:
    try:
        payload = json.loads(args.ocr_pages.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"cannot read {args.ocr_pages}: {exc}", file=sys.stderr)
        return 2
    report = ConsistencyGate(strict=not args.lenient).check(
        payload, page_count=args.page_count, entry_dir=args.entry_dir
    )
    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=1))
    else:
        for issue in report.issues:
            where = f"p{issue.page_index}" if issue.page_index is not None else "-"
            if issue.element_index is not None:
                where += f"#{issue.element_index}"
            print(f"{issue.severity:7} {issue.code:24} {where} {issue.detail}")
        print("ok" if report.ok else "FAILED", report.counts)
    return 0 if report.ok else 1


def _page_map(text: str | None, count: int) -> list[int]:
    if not text:
        return list(range(count))
    pages = [int(part) for part in text.split(",") if part.strip()]
    if len(set(pages)) != len(pages):
        raise ValueError(f"--page-map has duplicate book pages: {text}")
    return pages


def _occupied(out: Path) -> str | None:
    """Why ``out`` must not be written (it already holds an ocr_pages file or vendor archive files)."""
    if (out / "ocr_pages.json").exists():
        return f"{out / 'ocr_pages.json'} already exists"
    vendor = out / "raw" / "vendor"
    if vendor.is_dir() and any(vendor.iterdir()):
        return f"{vendor} is not empty"
    return None


def _convert(args: argparse.Namespace) -> int:
    converter: VendorConverter
    try:
        if args.vendor == "paddle":
            converter = PaddleVlConverter()
            lines = [
                json.loads(line)
                for line in args.result.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            count = sum(len(line["result"]["layoutParsingResults"]) for line in lines)
            page_map = _page_map(args.page_map, count)
            sizes = None
            if args.pdf is not None:
                from deeptutor.utils import pdf_backend

                try:
                    sizes = {
                        i: size
                        for i, size in enumerate(pdf_backend.page_sizes(args.pdf))
                        if i in page_map
                    }
                finally:
                    pdf_backend.shutdown()
            pages = converter.convert_job(
                lines, page_map=page_map, pdf_sizes_pt=sizes, result_file=args.result
            )
        else:
            converter = MinerUVlmConverter()
            layout = json.loads((args.result_dir / "layout.json").read_text(encoding="utf-8"))
            page_map = _page_map(args.page_map, len(layout["pdf_info"]))
            pages = converter.convert_dir(args.result_dir, page_map=page_map)
        if args.out is not None:
            busy = _occupied(args.out)
            if busy:
                raise ValueError(f"refusing to write: {busy}")
    except (
        OSError,
        ValueError,
        KeyError,
        IndexError,
        TypeError,
        AttributeError,
        ZeroDivisionError,
    ) as exc:
        print(f"convert failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    for page in pages:
        print(f"page {page.page_index}: {len(page.record['elements'])} elements")
    if args.out is not None:
        _write(args.out, converter, pages)
        print(f"written to {args.out}")
    return 0


def _write(out: Path, converter: VendorConverter, pages: list[ConvertedPage]) -> None:
    records = []
    for page in pages:
        record = dict(page.record)
        record["vendor_raw"] = VendorArchive.write(out, page.page_index, converter.engine, page.payload)
        records.append(record)
    document = {
        "schema": "ocr_pages",
        "version": 2,
        "engine": converter.doc_engine,
        "engine_version": converter.engine,
        "pages": records,
    }
    out.mkdir(parents=True, exist_ok=True)
    target = out / "ocr_pages.json"
    temporary = out / f".ocr_pages.json.{os.getpid()}.tmp"
    try:
        temporary.write_text(json.dumps(document, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    args = _build().parse_args(argv)
    if args.command == "backfill":
        from .backfill import run

        return run(args)
    return _gate(args) if args.command == "gate" else _convert(args)


if __name__ == "__main__":
    raise SystemExit(main())
