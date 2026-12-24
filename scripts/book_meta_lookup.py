#!/usr/bin/env python3
# MIT-licensed project file (not derived from DeepTutor sources).
"""Online ISBN (Open Library) and DOI (Crossref) lookups with a persistent cache.

    book_meta_lookup.py --candidates book_meta_candidates.json [--cache lookup.sqlite]
                        [--refresh] [--limit N] [--dry-run] [--out per_document.json]

Only validated ISBN-13 and DOI strings are sent. Cached hits, misses and permanent
4xx are not requested again (``--refresh`` re-requests everything but keeps a good record when
the refetch fails); errors are retried on the next run. ``--dry-run`` makes no request and prints
how many fetches would start. ``--cache`` defaults to ``PathService.get_book_meta_lookup_db()``.
``--out`` writes statistics and the per-document resolution (which ID resolved, status, chain).

Exit codes: 0 ok; 1 some lookups failed or a circuit breaker opened; 2 bad input or the cache
cannot be opened.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from deeptutor.services.rag.book_meta_lookup import (
    CacheError,
    CrossrefClient,
    LookupCache,
    OpenLibraryClient,
    lookup_all,
    plan_lookups,
)


def _positive_int(text: str) -> int:
    try:
        v = int(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"not an integer: {text!r}") from exc
    if v < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return v


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--candidates", required=True, type=Path)
    ap.add_argument("--cache", type=Path, default=None, help="sqlite cache (default: PathService book_meta_lookup.sqlite)")
    ap.add_argument("--refresh", action="store_true", help="re-request everything, ignoring the cache")
    ap.add_argument("--limit", type=_positive_int, default=None, help="at most N network fetches")
    ap.add_argument("--dry-run", action="store_true", help="report the number of fetches, make no request")
    ap.add_argument("--out", type=Path, default=None, help="write statistics and per-document results (JSON)")
    args = ap.parse_args(argv)

    try:
        cands = json.loads(args.candidates.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"cannot read candidates: {exc}", file=sys.stderr)
        return 2
    if not isinstance(cands, dict) or not isinstance(cands.get("documents"), list):
        print("invalid candidates: expected an object with a 'documents' list", file=sys.stderr)
        return 2

    cache_path = args.cache
    if cache_path is None:
        from deeptutor.services.path_service import get_path_service

        cache_path = get_path_service().get_book_meta_lookup_db()
    try:
        cache = LookupCache(cache_path)
    except CacheError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    try:
        with cache:
            if args.dry_run:
                st = plan_lookups(cands, cache, refresh=args.refresh, limit=args.limit)
                print(f"dry run: would fetch {st['would_fetch']} identifiers (no requests made)")
                print(
                    f"already cached: {st['cached']}; unique alternates possible after primary misses: "
                    f"{st['alternates_possible']}; malformed identifiers skipped: {st['invalid_id']}"
                )
                code = 0
            else:
                with OpenLibraryClient() as ol, CrossrefClient() as cr:
                    st = lookup_all(cands, cache=cache, ol=ol, cr=cr, refresh=args.refresh, limit=args.limit)
                print(
                    f"documents {st['documents']}; fetched {st['fetched']} "
                    f"(hit {st['hit']}, miss {st['miss']}, error {st['error']}, invalid {st['invalid']}); "
                    f"cached {st['cached']}; kept on error {st['kept_on_error']}, on refresh miss {st['kept_on_refresh_miss']}; skipped by limit {st['skipped_limit']}, "
                    f"by breaker {st['skipped_breaker']}; malformed ids {st['invalid_id']}; "
                    f"documents with ISBN record {st['isbn_resolved_docs']}; with Crossref record {st['doi_resolved_docs']}"
                )
                if st["breaker_open"]:
                    print(f"circuit breaker opened: {', '.join(st['breaker_open'])}", file=sys.stderr)
                code = 1 if (st["error"] or st["breaker_open"]) else 0
            if args.out is not None:
                summary = {k: v for k, v in st.items() if k != "per_document"}
                args.out.parent.mkdir(parents=True, exist_ok=True)
                args.out.write_text(
                    json.dumps({"stats": summary, "per_document": st["per_document"]}, ensure_ascii=False, indent=1),
                    encoding="utf-8",
                )

    except CacheError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return code


if __name__ == "__main__":
    sys.exit(main())
