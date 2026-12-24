#!/usr/bin/env python3
"""Upgrade legacy mastery plan paths into courses.

Dry run is the default: it lists every legacy plan path (a path with knowledge points, owned by no
conversation, not yet a course's path) with an AI-suggested course name and a JEV discipline guess, and
writes nothing. Review the output, set ``confirmed: true`` (and adjust ``canonical_name`` / ``discipline``)
on the rows to upgrade, then run ``--apply --map reviewed.json``. Path ids never change.

    python scripts/course_upgrade.py [--dry-run] [--no-suggest] [--out candidates.json]
    python scripts/course_upgrade.py --apply --map reviewed.json
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
import json
from pathlib import Path
import sys
from typing import Any

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


class CourseUpgradeCli:
    """Command line front end of :class:`LegacyPathUpgrader`."""

    def parser(self) -> argparse.ArgumentParser:
        parser = argparse.ArgumentParser(
            description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
        )
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument(
            "--dry-run", action="store_true", help="list candidates and write nothing (default)"
        )
        mode.add_argument(
            "--apply", action="store_true", help="create courses for confirmed rows of --map"
        )
        parser.add_argument(
            "--map", type=Path, help="reviewed JSON from a dry run (required with --apply)"
        )
        parser.add_argument(
            "--out", type=Path, help="write the dry-run candidates to this JSON file"
        )
        parser.add_argument(
            "--no-suggest", action="store_true", help="skip the AI name and discipline suggestion"
        )
        return parser

    def run(self, argv: list[str]) -> int:
        args = self.parser().parse_args(argv)
        from deeptutor.learning.course_upgrade import LegacyPathUpgrader

        upgrader = LegacyPathUpgrader()
        if args.apply:
            if args.map is None:
                print("--apply needs --map reviewed.json", file=sys.stderr)
                return 2
            results = upgrader.apply(upgrader.read_map(args.map))
            self.emit({"applied": results}, None)
            return 0 if all(item.get("ok") for item in results) else 1
        rows = self.run_coroutine(upgrader.candidates(suggest=not args.no_suggest))
        self.emit({"dry_run": True, "paths": rows}, args.out)
        return 0

    @staticmethod
    def run_coroutine(coroutine: Any) -> Any:
        """``asyncio.run`` that also works when the caller already runs an event loop."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(coroutine)
        with ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(copy_context().run, asyncio.run, coroutine).result()

    @staticmethod
    def emit(document: dict[str, Any], out: Path | None) -> None:
        text = json.dumps(document, ensure_ascii=False, indent=2)
        if out is not None:
            out.write_text(text + "\n", encoding="utf-8")
        print(text)


if __name__ == "__main__":
    raise SystemExit(CourseUpgradeCli().run(sys.argv[1:]))
