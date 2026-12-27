# MIT-licensed project file (not derived from DeepTutor sources).
"""Discipline helpers of the library_search retrieval: ``doc_meta`` readers, the scoped FTS executor and
the figure-route classifier.

There is no one-shot question classifier but a per-round scope that the query
model picks (``discipline_scope``). The executor here runs a round's queries on the books of the united
scope (the in-scope layer) and, when that layer is short of ``backfill_min`` distinct rows, one back-fill
retrieval over the whole KB adds rows marked ``backfill: True``. The scope is a preference: both layers are
judged by JEV; the marked layer ranks after the in-scope one and never passes the Q-GATE alone.

``classify_question`` stays only for the figure route of ``select_step_figures`` (the figure path is not
part of the scope change).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
import json
import logging
from pathlib import Path
import time
from typing import Any

from .lanes import FtsQueryExecutor
from .prompt_pack import LibrarySearchPrompts
from .query_expander import ConceptDecomposer
from .unified_pool import phase_normalized

DOC_META_FILENAME = "doc_meta.json"
MAIN_DISCIPLINES: tuple[str, ...] = (
    "math",
    "cs",
    "engineering",
    "physics",
    "chemistry",
    "medical",
    "other",
)
logger = logging.getLogger(__name__)


def additional_label_pairs(entry: Mapping[str, Any]) -> tuple[tuple[str, str], ...]:
    """Valid additional pairs, deduplicated; unknown mains are logged and ignored."""
    raw = entry.get("also_labels")
    if not isinstance(raw, list):
        return ()
    pairs: dict[tuple[str, str], None] = {}
    for pair in raw:
        if not isinstance(pair, Mapping):
            continue
        main, fine = pair.get("main"), pair.get("fine")
        if not isinstance(main, str) or main not in MAIN_DISCIPLINES:
            logger.warning("Ignoring also_labels pair with unknown main: %r", main)
            continue
        if isinstance(fine, str):
            pairs.setdefault((main, fine.strip()), None)
    return tuple(pairs)


# One-line glosses help the classifier; unknown discipline names are listed as they are.
GLOSSES = {
    "medicine": (
        "clinical and basic medicine (anatomy, physiology, pathology, pharmacology) AND the "
        "mathematics and physics taught in medical school (医用高等数学, 医学物理学); a math or "
        "physics question set in a medical context should also list medicine"
    ),
    "medical_chemistry": "chemistry taught for medicine",
    "math": (
        "mathematics: analysis, algebra, differential equations, complex analysis, "
        "probability (probability and statistics may list math and ml_optimization together); "
        "also the mathematical modelling of circuits, pendulums and vibrations (list the applied "
        "discipline as well)"
    ),
    "physics": "physics, electromagnetism, mechanics, optics, quantum",
    "electronics": "electric circuits and analog/digital electronics",
    "signal": "signals and systems, DSP, communications, information theory",
    "computer_systems": "programming, algorithms, operating systems, computer architecture",
    "networking": "computer networks, wireless, protocols",
    "embedded": "embedded systems, RTOS, drivers",
    "fpga": "FPGA and Zynq design",
    "ml_optimization": "machine learning, statistics and probability, optimization, graph theory",
}

_JSON_CACHE: dict[str, tuple[int, Any]] = {}


def _read_json_cached(path: Path) -> Any:
    """Parsed JSON of ``path``, re-read only when its mtime changes (``None`` if unreadable)."""
    try:
        stamp = path.stat().st_mtime_ns
    except OSError:
        return None
    key = str(path)
    cached = _JSON_CACHE.get(key)
    if cached is not None and cached[0] == stamp:
        return cached[1]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    _JSON_CACHE[key] = (stamp, data)
    return data


def kb_purpose(kb_base_dir: str | Path, kb_name: str) -> str:
    """``purpose`` of one ``kb_config.json`` entry (cached by file mtime)."""
    payload = _read_json_cached(Path(kb_base_dir) / "kb_config.json")
    entries = payload.get("knowledge_bases") if isinstance(payload, dict) else None
    entry = entries.get(kb_name) if isinstance(entries, dict) else None
    return str(entry.get("purpose") or "") if isinstance(entry, dict) else ""


def load_discipline_index(
    kb_dir: Path, *, include_also_labels: bool = True
) -> dict[str, list[str]]:
    """Legacy primary names plus additional mains; primary-only for display callers."""
    meta = _read_json_cached(Path(kb_dir) / DOC_META_FILENAME)
    if not isinstance(meta, dict):
        return {}
    index: dict[str, set[str]] = {}
    for key, entry in meta.items():
        discipline = entry.get("discipline") if isinstance(entry, dict) else None
        if isinstance(discipline, str) and discipline.strip():
            index.setdefault(discipline.strip(), set()).add(str(key))
        if include_also_labels and isinstance(entry, dict):
            for main, _fine in additional_label_pairs(entry):
                index.setdefault(main, set()).add(str(key))
    return {name: sorted(keys) for name, keys in sorted(index.items())}


def normalize_disciplines(raw: Any, known: Mapping[str, Any]) -> list[str]:
    """Valid disciplines only, in order and without duplicates; anything else yields ``[]``."""
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[str] = []
    for value in raw:
        name = value.strip() if isinstance(value, str) else ""
        if name in known and name not in out:
            out.append(name)
    return out


def build_classifier_prompt(question: str, known: Mapping[str, Any]) -> str:
    prompts = LibrarySearchPrompts.section("discipline_classifier")
    lines = [
        prompts["pick"],
        *[
            LibrarySearchPrompts.render(prompts["gloss"], name=name, gloss=GLOSSES.get(name, name))
            for name in known
        ],
        prompts["span_and_unsure"],
        prompts["rule"],
        prompts["json_only"],
        LibrarySearchPrompts.render(prompts["question"], question=question[:1000]),
    ]
    return "\n".join(lines)


def parse_classifier_reply(raw: str, known: Mapping[str, Any]) -> list[str]:
    """Disciplines of a reply; a ```json fence is accepted (shared with the concept parser)."""
    payload = ConceptDecomposer._json_object(raw)  # noqa: SLF001 - one shared de-fencing rule
    if not isinstance(payload, dict):
        return []
    return normalize_disciplines(payload.get("disciplines"), known)[:3]


async def classify_question(
    client: Any, question: str, known: Mapping[str, Any], *, timeout: float, **kwargs: Any
) -> tuple[list[str] | None, dict[str, Any] | None]:
    """``(disciplines, usage)``; ``None`` disciplines means the call or the parse failed."""
    if client is None or not known:
        return None, None
    prompt = build_classifier_prompt(question, known)
    usage: dict[str, Any] | None = None
    try:
        if hasattr(client, "complete_with_usage"):
            raw, usage = await asyncio.wait_for(client.complete_with_usage(prompt, **kwargs), timeout=timeout)
        else:
            raw = await asyncio.wait_for(client.complete(prompt, **kwargs), timeout=timeout)
        found = parse_classifier_reply(str(raw or ""), known)
    except Exception:  # noqa: BLE001 - a failed classifier means "do not filter"
        return None, usage
    return found, usage




class DisciplineFtsExecutor(FtsQueryExecutor):
    """FTS on the books of the round's united scope, plus one marked whole-KB back-fill per round.

    ``apply_scope`` is called by the ``ScopeBoard`` once per round, before the round's first query. A scope
    that names no book, or every book, states no preference: queries then run on the whole KB and no
    back-fill is needed (every row is in-scope).
    """

    def __init__(
        self,
        *args: Any,
        catalog: Any,
        backfill_min: int,
        clock: Callable[[], float] = time.monotonic,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.catalog = catalog
        self.backfill_min = max(0, int(backfill_min))
        self.clock = clock
        self.scope: Any = None
        self.scope_books: list[str] = []
        self.scope_keys: list[str] | None = None
        # "none" (not needed or not run), "done", "timeout" (dropped: search budget used up)
        self.backfill_status = "none"

    def apply_scope(self, scope: Any) -> None:
        keys = self.catalog.keys_for(scope)
        self.scope = scope
        self.scope_books = keys
        self.scope_keys = keys if keys and len(keys) < self.catalog.total else None

    def scope_labels(self) -> list[str]:
        """Old-style labels of the books the scope names (the figure route reads them).

        Empty when the scope states no preference (none, an unknown name, or every book): there is no
        discipline route to give the figure path then.
        """
        if self.scope_keys is None:
            return []
        return self.catalog.raw_names(self.scope_keys)

    async def execute(self, query: str) -> list[dict[str, Any]]:
        if self.scope_keys is None:
            return await super().execute(query)
        self.executed_queries.append(str(query))
        rows = await asyncio.to_thread(
            self.runner,
            self.storage_dir,
            queries=[str(query)],
            per_query_limit=self.per_query_limit,
            document_keys=self.scope_keys,
        )
        if self.row_filter is not None:
            rows = self.row_filter(list(rows))
        return rows

    async def backfill(
        self, query_texts: Sequence[str], n_in: int, deadline: float | None = None
    ) -> list[tuple[str, list[dict[str, Any]]]]:
        """One back-fill retrieval for a round's queries, up to ``backfill_min`` rows in all.

        Runs only when a scope is active and fewer than ``backfill_min`` distinct in-scope rows were found.
        Rows keep their AND/OR stage; the best ones across the queries (per-query normalized) are taken
        until the pool would hold ``backfill_min`` rows.
        """
        need = self.backfill_min - int(n_in)
        if self.scope_keys is None or need <= 0:
            return []
        in_scope = set(self.scope_keys)
        ranked: list[tuple[float, int, str, str, dict[str, Any]]] = []
        for text in query_texts:
            # The serial back-fill FTS stays inside the remaining search budget; when it runs
            # out the whole back-fill is dropped (never a half-ordered partial one).
            remaining = None if deadline is None else deadline - self.clock()
            if remaining is not None and remaining <= 0:
                self.backfill_status = "timeout"
                return []
            try:
                wide = await asyncio.wait_for(
                    asyncio.to_thread(
                        self.runner,
                        self.storage_dir,
                        queries=[str(text)],
                        per_query_limit=self.per_query_limit,
                        document_keys=None,
                    ),
                    timeout=remaining,
                )
            except TimeoutError:
                self.backfill_status = "timeout"
                return []
            rows = [row for row in wide if row.get("document_key") not in in_scope]
            norms = phase_normalized(
                [float(row.get("bm25_score") or 0.0) for row in rows], [row.get("match_stage") for row in rows]
            )
            for rank, (row, norm) in enumerate(zip(rows, norms, strict=True)):
                key = str(row.get("_key") or (row.get("document_key"), row.get("chunk_id")))
                ranked.append((-norm, rank, key, str(text), row))
        # Deterministic whatever order the lanes finished in: score, rank, then the row's key.
        ranked.sort(key=lambda item: item[:4])
        taken: dict[str, list[dict[str, Any]]] = {}
        seen: set[Any] = set()
        count = 0
        for _norm, _rank, _key, text, row in ranked:
            identity = row.get("_key") or (row.get("document_key"), row.get("chunk_id"), row.get("page_index"))
            if identity in seen:
                continue
            seen.add(identity)
            marked = dict(row)
            marked["backfill"] = True
            taken.setdefault(text, []).append(marked)
            count += 1
            if count >= need:
                break
        self.backfill_status = "done"
        out = []
        for text, rows in taken.items():
            if self.row_filter is not None:
                rows = [dict(r, backfill=True) for r in self.row_filter(list(rows))]
            out.append((text, rows))
        return out


__all__ = [
    "DisciplineFtsExecutor",
    "build_classifier_prompt",
    "classify_question",
    "kb_purpose",
    "load_discipline_index",
    "normalize_disciplines",
    "parse_classifier_reply",
]
