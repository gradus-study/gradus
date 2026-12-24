#!/usr/bin/env python3
"""Measure the peak resident memory of the source-figure read paths.

Run it in a fresh process per mode: ``ru_maxrss`` is a high-water mark, so a
mode measured after another one would inherit its peak.

    python scripts/measure_figure_index_peak.py \
        /path/to/data/knowledge_bases/<name> --mode read

Modes:

* ``read``     the student ``<img>`` path: ``VisualAssetStore.resolve``.
* ``index``    the slim index build only (no image bytes).
* ``manifest`` the legacy whole-file parse, kept for the before/after table.
* ``retrieve`` ``retrieve_visual`` for one exact ``asset_id``.

``--assert-no-full-parse`` fails the run if any ``json.loads`` receives more
than 100,000 characters, which is what the streaming rewrite removes.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import resource
import time
from typing import Any


class FigureIndexPeakProbe:
    """One measured operation against one knowledge base manifest."""

    MODES = ("read", "index", "manifest", "retrieve")
    FULL_PARSE_CHARS = 100_000
    ASSET_ID_HEAD = 4096

    def __init__(
        self,
        kb_dir: Path | str,
        asset_id: str = "",
        *,
        tracemalloc: bool = False,
        assert_no_full_parse: bool = False,
        repeat: int = 1,
    ) -> None:
        self.kb_dir = Path(kb_dir)
        self.kb_name = self.kb_dir.name
        self.asset_id = asset_id
        self.want_tracemalloc = tracemalloc
        self.assert_no_full_parse = assert_no_full_parse
        self.repeat = max(1, int(repeat))

    @staticmethod
    def rss_mb() -> float:
        """Absolute peak resident set of this process, in MiB."""
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024

    @staticmethod
    def percentile(samples: list[float], fraction: float) -> float:
        if not samples:
            return 0.0
        ordered = sorted(samples)
        index = min(len(ordered) - 1, max(0, round(fraction * (len(ordered) - 1))))
        return ordered[index]

    def discover_asset_id(self) -> str:
        """First asset id of the manifest, read through a bounded window."""
        if self.asset_id:
            return self.asset_id
        manifest = self.kb_dir / "visual_assets" / "manifest.json"
        with manifest.open("rb") as handle:
            head = handle.read(self.ASSET_ID_HEAD).decode("utf-8", "replace")
        match = re.search(r'"assets"\s*:\s*\{\s*"([0-9a-f]{64})"', head)
        if match is None:
            raise SystemExit(f"no asset id in the first {self.ASSET_ID_HEAD} bytes of {manifest}")
        self.asset_id = match.group(1)
        return self.asset_id

    def forbid_full_parse(self) -> None:
        """Fail if any caller decodes more than one manifest-sized JSON payload."""
        from deeptutor.services.rag import visual_assets

        real_loads = visual_assets.json.loads
        limit = self.FULL_PARSE_CHARS

        def guarded(payload: Any, *args: Any, **kwargs: Any) -> Any:
            length = len(payload) if isinstance(payload, (str, bytes, bytearray)) else 0
            if length > limit:
                raise AssertionError(
                    f"a {length}-character JSON payload was parsed whole; the read path "
                    "must stream the manifest"
                )
            return real_loads(payload, *args, **kwargs)

        visual_assets.json.loads = guarded

    def run(self, mode: str) -> dict[str, Any]:
        if mode not in self.MODES:
            raise SystemExit(f"unknown mode {mode!r}; choose from {', '.join(self.MODES)}")
        from deeptutor.services.rag.visual_assets import VisualAssetStore

        if self.assert_no_full_parse:
            self.forbid_full_parse()
        asset_id = self.discover_asset_id()
        store = VisualAssetStore(self.kb_dir)
        traced = None
        if self.want_tracemalloc:
            import tracemalloc

            tracemalloc.start()
        baseline = self.rss_mb()
        samples: list[float] = []
        entries = 0
        for _ in range(self.repeat):
            started = time.perf_counter()
            if mode == "read":
                result = store.resolve(asset_id)
                if not result.ok:
                    raise SystemExit(f"read failed: {result.status.value} ({result.reason})")
            elif mode == "index":
                result = store.index_cache.get(store.manifest, build=store._scan_manifest)
                if result.index is None:
                    raise SystemExit(f"index build failed: {result.status.value} ({result.reason})")
                entries = len(result.index)
            elif mode == "manifest":
                entries = len(store._read_manifest())
            else:
                from deeptutor.services.rag.source_visuals import retrieve_visual

                evidence = retrieve_visual(self.kb_dir, self.kb_name, asset_id=asset_id)
                if evidence.error:
                    raise SystemExit(f"retrieve_visual failed: {evidence.error}")
            samples.append(time.perf_counter() - started)
        peak = self.rss_mb()
        if traced is not None:
            import tracemalloc

            traced = tracemalloc.get_traced_memory()[1] / (1024 * 1024)
            tracemalloc.stop()
        return {
            "mode": mode,
            "kb": self.kb_name,
            "asset_id": asset_id[:12],
            "baseline_mb": round(baseline, 1),
            "peak_mb": round(peak, 1),
            "delta_mb": round(peak - baseline, 1),
            "elapsed_s": round(samples[-1], 3),
            "cold_ms": round(samples[0] * 1000, 1),
            "p50_ms": round(self.percentile(samples, 0.50) * 1000, 2),
            "p95_ms": round(self.percentile(samples, 0.95) * 1000, 2),
            "warm_p95_ms": round(self.percentile(samples[1:], 0.95) * 1000, 3),
            "repeat": self.repeat,
            "entries": entries,
            "tracemalloc_peak_mb": None if traced is None else round(traced, 1),
        }

    @classmethod
    def cli(cls, argv: list[str] | None = None) -> int:
        parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
        parser.add_argument("kb_dir", type=Path)
        parser.add_argument("--mode", default="read", choices=cls.MODES)
        parser.add_argument("--asset-id", default="")
        parser.add_argument("--repeat", type=int, default=1)
        parser.add_argument("--tracemalloc", action="store_true")
        parser.add_argument("--assert-no-full-parse", action="store_true")
        args = parser.parse_args(argv)
        probe = cls(
            args.kb_dir,
            args.asset_id,
            tracemalloc=args.tracemalloc,
            assert_no_full_parse=args.assert_no_full_parse,
            repeat=args.repeat,
        )
        print(json.dumps(probe.run(args.mode), ensure_ascii=False, indent=2))
        return 0


if __name__ == "__main__":
    raise SystemExit(FigureIndexPeakProbe.cli())
