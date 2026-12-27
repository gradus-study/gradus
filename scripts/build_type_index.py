#!/usr/bin/env python3
"""Label every chunk of one KB version once and store a type index.

The index lives next to the fulltext_index database at
``<storage_dir>/type_index/<version>.json``; ``version`` binds the judge model
and every chunk identity, so a rebuilt KB never reuses stale labels. A partial
file is written after each batch and reused on the next run, so an interrupted
build never pays twice for the same chunk.

Labelling calls a paid model for every chunk of ``--kb``; ``--max-cost`` stops the run.
The JEV key is read from the process environment at call time only.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from typing import Any

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from deeptutor.services.rag.pipelines.library_search.chunk_types import (  # noqa: E402
    ChunkIdentity,
)
from deeptutor.services.rag.pipelines.library_search.config import (  # noqa: E402
    LibrarySearchConfig,
)
from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage  # noqa: E402
from deeptutor.services.rag.pipelines.library_search.intent import (  # noqa: E402
    ChunkType,
    RetrievalIntent,
)
from deeptutor.services.rag.pipelines.library_search.type_index import (  # noqa: E402
    SCHEMA,
    index_path,
    index_version,
    read_chunk_rows,
)

DEFAULT_MAX_COST = 0.30
# With no known cost the spend ceiling cannot be checked, so a run
# stops after this many batches (32 chunks each) and must be resumed on purpose.
DEFAULT_UNKNOWN_COST_MAX_BATCHES = 25
LABEL_QUERY = "判断以下教材片段承担的类型。"
LABEL_INTENT = RetrievalIntent(
    intent_id="type_index",
    intent_text="判断教材片段承担的类型",
)


class JevTypeLabeller:
    """Production labeller: one ``JevJudge.score`` call with type questions per batch."""

    def __init__(self, config: LibrarySearchConfig) -> None:
        from deeptutor.services.rag.pipelines.library_search.judge import JevJudge

        self.config = config
        self.judge = JevJudge(config)

    async def label_chunks(self, texts: list[str]) -> SimpleNamespace:
        result = await self.judge.score(
            LABEL_QUERY,
            list(texts),
            max_requests=self.config.qgate_max_calls,
            intent=LABEL_INTENT,
            type_flags=[True] * len(texts),
        )
        # JudgeResult reports unreported input tokens as 0, so the
        # builder cannot tell "zero" from "unknown"; it records None rather
        # than a possibly false 0. Production JevJudge usage is unchanged.
        return SimpleNamespace(
            labels=[list(labels) for labels in result.labels],
            requests_used=int(result.requests_used),
            input_tokens=None,
            output_tokens=None,
            cost=result.cost,
        )


class TypeIndexBuild:
    """Resumable labelling state for one storage version."""

    def __init__(self, storage_dir: Path, judge_model: str) -> None:
        self.storage_dir = Path(storage_dir)
        self.judge_model = str(judge_model)
        rows = read_chunk_rows(storage.database_path(self.storage_dir))
        self.version = index_version(self.judge_model, rows)
        self.chunks: dict[str, str] = {}
        for row in rows:
            chunk_id = ChunkIdentity.of(row)[0]
            self.chunks.setdefault(chunk_id, str(row.get("content") or ""))
        self.labels: dict[str, list[str]] = {}
        # Chunks this run sent but got no valid label for; they stay pending.
        self.unlabelled: set[str] = set()
        self.usage: dict[str, Any] = {
            "requests": 0,
            "batches": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "cost": 0.0,
        }
        self._resume()

    def _resume(self) -> None:
        path = index_path(self.storage_dir, self.version, partial=True)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if (
            not isinstance(payload, dict)
            or payload.get("schema") != SCHEMA
            or payload.get("version") != self.version
            or not isinstance(payload.get("labels"), dict)
        ):
            return
        self.labels = {
            str(key): [str(label) for label in value]
            for key, value in payload["labels"].items()
            if str(key) in self.chunks and isinstance(value, list)
        }
        usage = payload.get("usage")
        if isinstance(usage, dict):
            for key in self.usage:
                if key in usage:
                    self.usage[key] = usage[key]

    @property
    def pending(self) -> list[str]:
        """Unlabelled chunks not yet tried in this run."""
        return [
            chunk_id
            for chunk_id in self.chunks
            if chunk_id not in self.labels and chunk_id not in self.unlabelled
        ]

    @property
    def complete(self) -> bool:
        return all(chunk_id in self.labels for chunk_id in self.chunks)

    @staticmethod
    def _valid(labels: Any) -> list[str]:
        values = labels if isinstance(labels, (list, tuple)) else []
        return list(dict.fromkeys(str(label) for label in values if ChunkType.is_valid(label)))

    @staticmethod
    def _add(total: Any, value: Any, kind: type) -> Any:
        """Sum known usage; once a value is unknown the total stays unknown (None)."""
        if total is None or value is None or isinstance(value, bool):
            return None
        if not isinstance(value, (int, float)):
            return None
        return kind(total) + kind(value)

    def record(self, chunk_ids: list[str], batch: Any) -> int:
        """Store valid labels; return how many chunks got one.

        A chunk with no valid label (empty answer, or missing because the
        judge ran out of budget) is not written and stays pending.
        """
        raw = list(getattr(batch, "labels", []) or [])
        labelled = 0
        for index, chunk_id in enumerate(chunk_ids):
            labels = self._valid(raw[index] if index < len(raw) else [])
            if labels:
                self.labels[chunk_id] = labels
                labelled += 1
            else:
                self.unlabelled.add(chunk_id)
        self.usage["requests"] = int(self.usage["requests"] or 0) + max(
            0, int(getattr(batch, "requests_used", 0) or 0)
        )
        self.usage["batches"] = int(self.usage["batches"] or 0) + 1
        self.usage["input_tokens"] = self._add(
            self.usage["input_tokens"], getattr(batch, "input_tokens", None), int
        )
        self.usage["output_tokens"] = self._add(
            self.usage["output_tokens"], getattr(batch, "output_tokens", None), int
        )
        self.usage["cost"] = self._add(self.usage["cost"], getattr(batch, "cost", None), float)
        return labelled

    def payload(self, complete: bool) -> dict[str, Any]:
        return {
            "schema": SCHEMA,
            "version": self.version,
            "judge_model": self.judge_model,
            "chunk_count": len(self.chunks),
            "complete": bool(complete),
            "labels": {chunk_id: list(self.labels[chunk_id]) for chunk_id in self.chunks if chunk_id in self.labels},
            "usage": dict(self.usage),
        }

    def write(self, complete: bool) -> dict[str, Any]:
        payload = self.payload(complete)
        path = index_path(self.storage_dir, self.version, partial=not complete)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        os.replace(temporary, path)
        if complete:
            index_path(self.storage_dir, self.version, partial=True).unlink(missing_ok=True)
        return payload


async def _label(
    build: TypeIndexBuild,
    judge: Any,
    *,
    batch_size: int,
    stop_after_batches: int | None,
    max_cost: float | None,
    unknown_cost_max_batches: int,
) -> dict[str, Any]:
    size = max(1, int(batch_size))
    done = 0
    while build.pending:
        if stop_after_batches is not None and done >= int(stop_after_batches):
            break
        cost = build.usage.get("cost")
        if max_cost is not None and cost is not None and float(cost) >= float(max_cost):
            break
        if cost is None and done >= max(0, int(unknown_cost_max_batches)):
            print(
                f"warning: cost unknown; stopped after {done} batches "
                "(rerun to resume, or raise --unknown-cost-max-batches)",
                file=sys.stderr,
            )
            break
        chunk_ids = build.pending[:size]
        batch = await judge.label_chunks([build.chunks[chunk_id] for chunk_id in chunk_ids])
        labelled = build.record(chunk_ids, batch)
        done += 1
        if labelled == 0:
            print("warning: a batch returned no valid label; stopped", file=sys.stderr)
            break
        if build.pending:
            build.write(complete=False)
    return build.write(complete=build.complete)


def build_type_index(
    *,
    storage_dir: Path,
    judge: Any,
    judge_model: str,
    batch_size: int = 32,
    stop_after_batches: int | None = None,
    max_cost: float | None = None,
    unknown_cost_max_batches: int = DEFAULT_UNKNOWN_COST_MAX_BATCHES,
) -> dict[str, Any]:
    """Label every unlabelled chunk; return the final or partial index payload.

    Stops early (partial file, ``complete=False``) at ``stop_after_batches``,
    at ``max_cost`` when the cost is known, after ``unknown_cost_max_batches``
    when it is not, or when a batch yields no valid label.
    """
    build = TypeIndexBuild(Path(storage_dir), judge_model)
    return asyncio.run(
        _label(
            build,
            judge,
            batch_size=batch_size,
            stop_after_batches=stop_after_batches,
            max_cost=max_cost,
            unknown_cost_max_batches=unknown_cost_max_batches,
        )
    )


def _resolve_storage_dir(kb: str, kb_base_dir: str) -> Path | None:
    from deeptutor.services.rag.index_probe import latest_published_fulltext_index_version
    from deeptutor.services.rag.kb_paths import resolve_kb_dir

    version = latest_published_fulltext_index_version(resolve_kb_dir(kb_base_dir, kb))
    if version is None:
        return None
    return Path(str(version["storage_path"]))


def _inside_kb(storage_dir: Path, kb: str, kb_base_dir: str) -> bool:
    """True when an explicit ``--storage-dir`` lies inside the named KB."""
    from deeptutor.services.rag.kb_paths import resolve_kb_dir

    try:
        root = Path(resolve_kb_dir(kb_base_dir, kb)).resolve()
        Path(storage_dir).resolve().relative_to(root)
    except (ValueError, OSError):
        return False
    return True


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--kb", required=True)
    parser.add_argument("--storage-dir", default="")
    parser.add_argument("--kb-base-dir", default="data/knowledge_bases")
    parser.add_argument("--batch-size", type=int, default=32)
    parser.add_argument("--max-cost", type=float, default=DEFAULT_MAX_COST)
    parser.add_argument(
        "--unknown-cost-max-batches", type=int, default=DEFAULT_UNKNOWN_COST_MAX_BATCHES
    )
    args = parser.parse_args(argv)
    if args.storage_dir and not _inside_kb(Path(args.storage_dir), args.kb, args.kb_base_dir):
        print(
            f"refused: --storage-dir must be inside the {args.kb} knowledge base",
            file=sys.stderr,
        )
        return 2
    storage_dir = (
        Path(args.storage_dir)
        if args.storage_dir
        else _resolve_storage_dir(args.kb, args.kb_base_dir)
    )
    if storage_dir is None or not storage.database_path(storage_dir).is_file():
        print("no full-text index found for the knowledge base", file=sys.stderr)
        return 3
    config = LibrarySearchConfig.from_env()
    if not config.is_configured():
        print("JEV URL or key environment variable is not set", file=sys.stderr)
        return 3
    result = build_type_index(
        storage_dir=storage_dir,
        judge=JevTypeLabeller(config),
        judge_model=config.jev_model,
        batch_size=args.batch_size,
        max_cost=args.max_cost,
        unknown_cost_max_batches=args.unknown_cost_max_batches,
    )
    print(
        json.dumps(
            {
                "version": result["version"],
                "complete": result["complete"],
                "chunk_count": result["chunk_count"],
                "labelled": len(result["labels"]),
                "usage": result["usage"],
            },
            ensure_ascii=False,
        )
    )
    return 0 if result["complete"] else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
