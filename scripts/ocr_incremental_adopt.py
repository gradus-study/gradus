"""Adopt left-over complete paid OCR books into the incremental runner's OCR cache.

Admin script around ``deeptutor.services.ocr_incremental.adopt.adopt_books`` (no source page
count is known here, so only single-part books are adopted; a multi-part book is refused with a
warning and adopted by the runner when its sha is uploaded).  The source directories are only
read; the only writes are new ``<work-root>/<sha16>/`` entries (an existing one is never
overwritten).  No engine, no network.

Usage::

    python scripts/ocr_incremental_adopt.py --dir <books dir> [--dir ...] --work-root <runner work root>

The runner's work root is ``<runtime state dir>/ocr_incremental/work``.  Stop the server first
(or accept that a running batch may adopt the same book; the per-sha lock keeps that safe).
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import argparse
import logging
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dir", action="append", required=True, type=Path, help="directory to adopt from")
    parser.add_argument("--work-root", required=True, type=Path, help="the runner's OCR work root")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    from deeptutor.services.ocr_incremental.adopt import adopt_books

    total = 0
    for directory in args.dir:
        adopted = adopt_books(directory, work_root=args.work_root)
        total += len(adopted)
        for sha in adopted:
            print(f"adopted {sha} from {directory}")
    print(f"total adopted: {total}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
