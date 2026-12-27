"""Concept-level iterative retrieval for questions with two or more concepts.

Each concept has its own pool of at most ``POOL_ROWS`` rows, taken
round-robin by rank over that concept's FTS queries, and judged against the concept's
sub-question (its own score cache); the sub-question scores stand in for the whole-question score
of those rows in the shared seats. The whole question still judges a shortlist of at most
``WHOLE_SHORTLIST_ROWS`` other rows.

A concept is covered when its best sub-question score is at least ``concept_cover_min_jev``
(T). Uncovered concepts get one targeted second round: one rewrite call naming the concept, what
was found (title, type, score) and the missing required types, plus deterministic variants, run
only in the books of round one, and only while at most ``ROUND_TWO_MAX_ELAPSED`` seconds have
passed. The second round judges its rows against the targeted sub-question (the sub-question with
the missing types), so a row found again is judged for what is now asked.

``ConceptSeatSelector`` gives each covered concept one guaranteed seat (its best row by
sub-question score) and at most ``MAX_SEATS`` seats per concept; the rest follow the ranked order.

A single-concept plan never comes here: it is the unchanged single path.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
import dataclasses
import json
import re
from typing import Any

from .intent import ChunkType, RetrievalIntent, match_required_type
from .prompt_pack import LibrarySearchPrompts
from .query_expander import ConceptDecomposer, ConceptPlan, DefinitionSubquery

_CJK = re.compile(r"[㐀-䶿一-鿿豈-﫿]")


class ConceptRoundLimits:
    """Fixed sizes of the concept rounds."""

    POOL_ROWS = 24
    WHOLE_SHORTLIST_ROWS = 24
    QUERY_LIMIT = 4
    # Lane rank (1-based count) of the whole-question hits that always get a whole score.
    BRIDGE_LANE_RANK = 4
    ROUND_TWO_MAX_ELAPSED = 30.0
    # Round two ends by this elapsed time (from search start) at the latest, or at the global
    # deadline when that is earlier.
    ROUND_TWO_END_ELAPSED = 45.0
    REWRITE_QUERIES = 2
    MAX_SEATS = 3


class SubQuestion:
    """The sub-question of a concept and its targeted round-two form."""

    _TYPE_EN = {
        ChunkType.DEFINITION: "definition",
        ChunkType.THEOREM_STATEMENT: "theorem statement",
        ChunkType.PROOF: "proof",
        ChunkType.EXAMPLE: "worked example",
        ChunkType.APPLICATION: "application",
        ChunkType.EXERCISE: "exercise",
        ChunkType.FIGURE: "figure",
        ChunkType.OTHER: "explanation",
    }

    @staticmethod
    def chinese(question: str) -> bool:
        return bool(_CJK.search(str(question or "")))

    @classmethod
    def of(cls, concept: str, plan: ConceptPlan, question: str, intent: RetrievalIntent | None) -> str:
        """The reply's sub-question when it names the concept, else a template naming only this concept."""
        given = str(plan.sub_questions.get(concept) or "").strip()
        if given and concept.casefold() in given.casefold():
            return given
        types = list(intent.required_types) if intent is not None else []
        if cls.chinese(question):
            wanted = f"（{'、'.join(types)}）" if types else ""
            return f"教材中关于“{concept}”的内容{wanted}是什么？"
        wanted = ", ".join(cls._TYPE_EN.get(label, label) for label in types)
        return f"What does the textbook say about {concept}" + (f" ({wanted})?" if wanted else "?")

    @classmethod
    def targeted(cls, sub_question: str, missing: Sequence[str], question: str) -> str:
        labels = list(missing) or [ChunkType.DEFINITION]
        if cls.chinese(question):
            return f"{sub_question}（需要：{'、'.join(labels)}）"
        return f"{sub_question} (needed: {', '.join(cls._TYPE_EN.get(label, label) for label in labels)})"


class ConceptVariants:
    """Deterministic query variants (no model call)."""

    # The forms follow the script of the concept's head term, because a form in
    # the other language only adds noise rows (and an OR over "is" costs a slow FTS query).
    # CJK head term: "所谓{c}" and "{c} 称为" (these bring ode-10 p20 in at rank 2 and 6).
    # Latin head term: "{c} is called" and "{c} is defined as". A mixed concept follows its first
    # letter or CJK character; a concept without either takes the Latin forms.
    DEFINITION_FORMS_CJK = ("{c} 称为", "所谓{c}")
    DEFINITION_FORMS_LATIN = ("{c} is called", "{c} is defined as")
    SUFFIXES = {
        ChunkType.PROOF: ("证明", "proof"),
        ChunkType.EXAMPLE: ("例题", "example"),
        ChunkType.EXERCISE: ("习题", "exercise"),
        ChunkType.THEOREM_STATEMENT: ("定理", "theorem"),
    }

    @classmethod
    def definition_forms(cls, text: str) -> tuple[str, ...]:
        """The definition forms of ``text`` by the script of its head term (see above)."""
        for char in text:
            if _CJK.match(char):
                return cls.DEFINITION_FORMS_CJK
            if char.isascii() and char.isalpha():
                return cls.DEFINITION_FORMS_LATIN
        return cls.DEFINITION_FORMS_LATIN

    @classmethod
    def of(cls, concept: str, missing: Sequence[str]) -> list[str]:
        text = " ".join(str(concept or "").split())
        if not text:
            return []
        labels = list(missing)
        variants: list[str] = []
        if not labels or ChunkType.DEFINITION in labels:
            variants.extend(form.format(c=text) for form in cls.definition_forms(text))
        for label in labels:
            variants.extend(f"{text} {suffix}" for suffix in cls.SUFFIXES.get(label, ()))
        return list(dict.fromkeys(variants))

    @classmethod
    def need_more(cls, query: str, required_types: Sequence[str]) -> tuple[str, ...]:
        """The planner query, its definition variants and its type-suffix variants."""
        base = " ".join(str(query or "").split())
        forms = [form.format(c=base) for form in cls.definition_forms(base)]
        suffixes = [f"{base} {suffix}" for label in required_types for suffix in cls.SUFFIXES.get(label, ())]
        # The pipeline runs the first four (``CONCEPT_QUERY_LIMIT``) plus the definition subquery.
        return tuple(dict.fromkeys([base, *forms, *suffixes]))


class ConceptPoolBuilder:
    """At most ``limit`` distinct rows, round-robin by rank over a concept's query hit lists."""

    @staticmethod
    def round_robin(hit_lists: Sequence[Sequence[dict[str, Any]]], limit: int) -> list[dict[str, Any]]:
        picked: list[dict[str, Any]] = []
        seen: set[Any] = set()
        depth = max((len(rows) for rows in hit_lists), default=0)
        for rank in range(depth):
            for rows in hit_lists:
                if len(picked) >= limit:
                    return picked
                if rank >= len(rows):
                    continue
                row = rows[rank]
                if row["_key"] in seen:
                    continue
                seen.add(row["_key"])
                picked.append(row)
        return picked


class ConceptState:
    """One concept of a multi-concept question across the rounds."""

    def __init__(self, concept: str, sub_question: str) -> None:
        self.concept = concept
        self.sub_question = sub_question
        self.queries: dict[int, list[str]] = {}
        self.pools: dict[int, list[dict[str, Any]]] = {}
        self.caches: dict[int, dict[tuple[Any, ...], float | None]] = {}
        self.round_questions: dict[int, str] = {}
        self.rewrite: list[str] = []
        self.missing: list[str] = []

    def scores(self) -> dict[tuple[Any, ...], float]:
        """Best sub-question score of every row judged for this concept (any round)."""
        best: dict[tuple[Any, ...], float] = {}
        for cache in self.caches.values():
            for key, value in cache.items():
                if value is not None and (key not in best or float(value) > best[key]):
                    best[key] = float(value)
        return best

    def best(self, round_no: int | None = None) -> float | None:
        caches = [self.caches.get(round_no, {})] if round_no is not None else list(self.caches.values())
        values = [float(v) for cache in caches for v in cache.values() if v is not None]
        return max(values) if values else None

    def covered(self, threshold: float) -> bool:
        best = self.best()
        return best is not None and best >= float(threshold)

    def rows(self) -> list[dict[str, Any]]:
        seen: set[Any] = set()
        out: list[dict[str, Any]] = []
        for round_no in sorted(self.pools):
            for row in self.pools[round_no]:
                if row["_key"] not in seen:
                    seen.add(row["_key"])
                    out.append(row)
        return out


class ConceptCoverage:
    """Per-question state of the concept rounds.

    ``mode`` is ``"multi"`` (two or more concepts: own pools, sub-question scores) or ``"single"``
    (one concept: the single path judges round one against the whole question, which is the
    concept's sub-question; only the coverage check and the targeted second round are added).

    Pools are disjoint: a row found by several concepts belongs to the concept whose query ranks it
    best (AND-stage hits before OR-fill hits, then rank, then concept order), so no row is judged
    twice in round one. Round two admits rows not judged yet; a row the concept already judged is
    judged again under the targeted sub-question only when it was a near miss (soft seat floor <=
    score < T) in multi mode, and always in single mode (round one judged it against the whole
    question, not against the targeted sub-question).
    """

    def __init__(
        self,
        plan: ConceptPlan,
        *,
        question: str,
        intent: RetrievalIntent | None,
        threshold: float,
        request_cap: int,
        soft_min: float = 1.2,
        mode: str = "multi",
    ) -> None:
        self.plan = plan
        self.question = question
        self.intent = intent
        self.threshold = float(threshold)
        self.soft_min = float(soft_min)
        self.request_cap = int(request_cap)
        self.mode = mode
        self.states = [
            ConceptState(c, question if mode == "single" else SubQuestion.of(c, plan, question, intent))
            for c in plan.concepts
        ]
        self.rounds: list[dict[str, Any]] = []
        self.second_round = "not_needed"
        # The round-two rewrite call (usage joins the plan's ``concept_usage``).
        self.rewrite_calls = 0
        self.rewrite_usage: dict[str, Any] | None = None
        self.published: set[Any] = set()
        # Bridge rows (top lane hits a concept pool had scored): whole and sub scores.
        self.bridge: dict[Any, dict[str, Any]] = {}
        self.book_scope: list[str] = []
        self.owners: dict[Any, str] = {}
        # Single mode: concept-only rows that round one did not judge (round two may).
        self.deferred: set[Any] = set()

    # ---- round building ------------------------------------------------

    @staticmethod
    def round_one_queries(plan: ConceptPlan, concept: str) -> list[str]:
        """The concept's queries (at most ``QUERY_LIMIT``) plus its definition subquery."""
        texts = list(plan.queries.get(concept, ()))[: ConceptRoundLimits.QUERY_LIMIT]
        for extra in DefinitionSubquery.of(concept):
            if extra not in texts:
                texts.append(extra)
        # The deterministic definition variants (FTS only; the pool stays 24 rows).
        for extra in ConceptVariants.of(concept, [ChunkType.DEFINITION]):
            if extra not in texts:
                texts.append(extra)
        return texts

    def assign(
        self,
        round_no: int,
        hits_by_state: Sequence[tuple[ConceptState, Sequence[tuple[str, Sequence[dict[str, Any]]]]]],
        judged: Mapping[Any, Any] | None = None,
        limit: int = ConceptRoundLimits.POOL_ROWS,
        carried: Sequence[dict[str, Any]] = (),
    ) -> None:
        """Build each concept's pool of ``round_no`` from its query hits (disjoint, round-robin by rank).

        ``carried`` rows (single mode: deferred round-one concept rows) lead the first concept's lists.
        """
        claims: dict[Any, tuple[tuple[int, int, int], str]] = {}
        for index, (state, hits) in enumerate(hits_by_state):
            for _text, rows in hits:
                for rank, row in enumerate(rows):
                    stage = 0 if str(row.get("match_stage") or "AND") == "AND" else 1
                    claim = ((stage, rank, index), state.concept)
                    key = row["_key"]
                    if key not in claims or claim[0] < claims[key][0]:
                        claims[key] = claim
        for position, (state, hits) in enumerate(hits_by_state):
            state.queries[round_no] = [text for text, _rows in hits]
            if position == 0 and carried:
                for row in carried:
                    claims.setdefault(row["_key"], ((-1, 0, 0), state.concept))
                hits = [("", list(carried)), *hits]
            lists = [
                [
                    row
                    for row in rows
                    if (
                        self.owners.get(row["_key"], claims[row["_key"]][1])
                        if round_no <= 1
                        else claims[row["_key"]][1]
                    )
                    == state.concept
                    and self._admit(state, row["_key"], round_no, judged or {})
                ]
                for _text, rows in hits
            ]
            state.pools[round_no] = ConceptPoolBuilder.round_robin(lists, limit)
            for row in state.pools[round_no]:
                self.owners.setdefault(row["_key"], state.concept)

    def _admit(self, state: ConceptState, key: Any, round_no: int, judged: Mapping[Any, Any]) -> bool:
        if round_no <= 1:
            return True
        own = state.scores().get(key)
        if self.mode == "single":
            return own is None and judged.get(key) is None
        if own is not None:
            return self.soft_min <= own < self.threshold
        if judged.get(key) is not None:
            return False
        # A row another concept judged below T is open to this concept's round two.
        return not any(
            other is not state and (other.scores().get(key) or 0.0) >= self.threshold for other in self.states
        )

    def adopt(self, score_cache: Mapping[Any, float | None]) -> None:
        """Single mode: the concept's sub-question is the whole question, so every whole-question
        score of round one counts for its coverage."""
        for state in self.states:
            state.caches[1] = {key: value for key, value in score_cache.items() if value is not None}

    async def score_round(
        self,
        round_no: int,
        *,
        score_into: Callable[..., Awaitable[None]],
        max_items: int,
        prepare: Callable[[list[dict[str, Any]]], Awaitable[None]] | None = None,
        states: Sequence[ConceptState] | None = None,
    ) -> None:
        """Judge each concept's pool of ``round_no`` against its (targeted) sub-question."""
        for state in states if states is not None else self.states:
            pool = state.pools.get(round_no) or []
            cache = state.caches.setdefault(round_no, {})
            if not pool:
                continue
            if prepare is not None:
                await prepare([row for row in pool if row["_key"] not in cache])
            query = state.round_questions.get(round_no) or state.sub_question
            await score_into(pool, query=query, max_items=max(int(max_items), ConceptRoundLimits.POOL_ROWS), cache=cache)

    def publish(self, score_cache: dict[tuple[Any, ...], float | None]) -> None:
        """Variant B: a row's best sub-question score is its shared-seat score when it has no whole score."""
        best: dict[Any, float] = {}
        for state in self.states:
            for key, value in state.scores().items():
                if key not in best or value > best[key]:
                    best[key] = value
        for key, value in best.items():
            if key in self.published or score_cache.get(key) is None:
                score_cache[key] = value
                self.published.add(key)

    def apply_bridge(
        self, score_cache: dict[tuple[Any, ...], float | None], whole: Mapping[Any, float | None]
    ) -> None:
        """A bridge row's seat/ranking score is ``max(whole, sub)``.

        ``whole`` holds the whole-question scores of top lane hits that a concept pool had already
        scored; the sub-question score stays what ``publish`` wrote.
        """
        for key, value in whole.items():
            if value is None:
                continue
            sub = score_cache.get(key) if key in self.published else None
            # Raw scores decide the basis (rounding is for the trace only: a near tie must not flip it).
            self.bridge[key] = {"whole": float(value), "sub": None if sub is None else float(sub)}
            score_cache[key] = float(value) if sub is None else max(float(sub), float(value))

    def basis(self, key: Any) -> str:
        """``"whole"`` or ``"sub"``: which score the row's shared score comes from."""
        info = self.bridge.get(key)
        if info is not None:
            return "whole" if info["sub"] is None or info["whole"] >= info["sub"] else "sub"
        return "sub" if key in self.published else "whole"

    def row_info(self, candidate: Mapping[str, Any]) -> dict[str, Any]:
        """Per-row trace record: owner concept, score basis and the scores."""
        key = candidate.get("_key")
        info = self.bridge.get(key) or {}
        return {
            "chunk_id": candidate.get("chunk_id") or candidate.get("id"),
            "concept": self.owner(key),
            "jev_basis": self.basis(key),
            "jev_score": candidate.get("jev_score"),
            "bridge": bool(info),
            "whole_score": None if info.get("whole") is None else round(info["whole"], 3),
            "sub_score": None if info.get("sub") is None else round(info["sub"], 3),
        }

    def owner(self, key: Any) -> str | None:
        """The concept whose sub-question scored the row highest (None for whole-question-only rows)."""
        found: tuple[float, str] | None = None
        for state in self.states:
            value = state.scores().get(key)
            if value is not None and (found is None or value > found[0]):
                found = (value, state.concept)
        return found[1] if found is not None else None

    def rows(self) -> list[dict[str, Any]]:
        """Rows of the concept pools (single mode: of round two only; round one is the unified pool)."""
        seen: set[Any] = set()
        out: list[dict[str, Any]] = []
        for state in self.states:
            if self.mode == "multi":
                rows = state.rows()
            else:
                rows = [row for number in sorted(state.pools) if number > 1 for row in state.pools[number]]
            for row in rows:
                if row["_key"] not in seen:
                    seen.add(row["_key"])
                    out.append(row)
        return out

    def candidates(
        self, pool: Sequence[dict[str, Any]], score_cache: Mapping[Any, float | None]
    ) -> list[dict[str, Any]]:
        """The judged rows of the unified pool, then the scored concept-pool rows not in it.

        Single mode keeps unjudged pool rows too (the single path), except deferred concept-only rows
        that round two did not judge. A pool row takes the fragment merge of its concept-pool twin.
        """
        twins = {row["_key"]: row for row in self.rows()}
        out = []
        for row in pool:
            judged = score_cache.get(row["_key"]) is not None
            if not judged and (self.mode == "multi" or row["_key"] in self.deferred):
                continue
            twin = twins.get(row["_key"])
            if twin is not None and twin is not row:
                for field in ("_judge_text", "merged_neighbour"):
                    if twin.get(field) and not row.get(field):
                        row[field] = twin[field]
            out.append(row)
        keys = {row["_key"] for row in out}
        start = len(pool)
        for row in self.rows():
            if row["_key"] in keys or score_cache.get(row["_key"]) is None:
                continue
            keys.add(row["_key"])
            row["_first_index"] = start + len(out)
            out.append(row)
        return out

    @classmethod
    def single_trace(
        cls,
        plan: ConceptPlan,
        hits: Sequence[tuple[str, str, Sequence[dict[str, Any]]]],
        score_cache: Mapping[Any, float | None],
        *,
        question: str,
        threshold: float,
        requests_used: int,
        request_cap: int,
        seconds: float | None,
    ) -> dict[str, Any]:
        """The per-concept trace rows of a plan on the single path: the whole question is the concept's sub-question."""
        concepts = []
        for concept in plan.concepts:
            keys = {row.get("_key") for owner, _text, rows in hits if owner == concept for row in rows}
            values = [float(v) for key in keys if (v := score_cache.get(key)) is not None]
            best = max(values) if values else None
            concepts.append(
                {
                    "concept": concept,
                    "sub_question": question,
                    "queries": sum(1 for owner, _text, _rows in hits if owner == concept),
                    "pool_size": len(keys),
                    "best_sub_jev": round(best, 3) if best is not None else None,
                    "covered": bool(best is not None and best >= float(threshold)),
                }
            )
        return {
            "mode": "single",
            "concepts": concepts,
            "rounds": [{"round": 1, "latency_seconds": round(float(seconds or 0.0), 3)}],
            "threshold": float(threshold),
            "second_round": "single_path",
            "jev_requests": int(requests_used),
            "jev_request_cap": int(request_cap),
        }

    def uncovered(self) -> list[ConceptState]:
        return [state for state in self.states if not state.covered(self.threshold)]

    def covered_concepts(self) -> list[str]:
        return [state.concept for state in self.states if state.covered(self.threshold)]

    def record_round(self, round_no: int, seconds: float, reason: str | None = None, **extra: Any) -> None:
        entry: dict[str, Any] = {"round": int(round_no), "latency_seconds": round(max(0.0, float(seconds)), 3)}
        if reason is not None:
            entry["reason"] = reason
        entry["concepts"] = [s.concept for s in self.states if round_no in s.pools]
        entry.update(extra)
        self.rounds.append(entry)

    # ---- round two -----------------------------------------------------

    def missing_types(self, state: ConceptState, labels_of: Callable[[Any], Sequence[str]]) -> list[str]:
        """Required types that no row of the concept at or above T carries."""
        required = list(self.intent.required_types) if self.intent is not None else []
        if not required:
            return []
        scores = state.scores()
        found = {
            label
            for row in state.rows()
            if scores.get(row["_key"], -1.0) >= self.threshold
            for label in labels_of(row["_key"])
        }
        return [label for label in required if match_required_type(list(found), [label]) is None]

    @staticmethod
    def found_summary(
        state: ConceptState, labels_of: Callable[[Any], Sequence[str]], limit: int = 3
    ) -> list[dict[str, Any]]:
        scores = state.scores()
        ranked = sorted(
            (row for row in state.rows() if row["_key"] in scores), key=lambda row: -scores[row["_key"]]
        )
        return [
            {
                "title": str(row.get("file_name") or row.get("document_key") or ""),
                "page": row.get("page"),
                "types": list(labels_of(row["_key"]))[:2],
                "score": round(scores[row["_key"]], 2),
            }
            for row in ranked[:limit]
        ]

    # ---- trace ---------------------------------------------------------

    def trace(self, *, requests_used: int) -> dict[str, Any]:
        concepts = []
        for state in self.states:
            best = state.best()
            concepts.append(
                {
                    "concept": state.concept,
                    "sub_question": state.sub_question,
                    "queries": sum(len(v) for v in state.queries.values()),
                    "queries_by_round": {str(k): len(v) for k, v in sorted(state.queries.items())},
                    "pool_size": len(state.rows()),
                    "pool_by_round": {str(k): len(v) for k, v in sorted(state.pools.items())},
                    "best_sub_jev": round(best, 3) if best is not None else None,
                    "best_sub_jev_by_round": {
                        str(k): (round(v, 3) if (v := state.best(k)) is not None else None)
                        for k in sorted(state.caches)
                    },
                    "covered": bool(state.covered(self.threshold)),
                    "missing_types": list(state.missing),
                    "rewrite": list(state.rewrite),
                }
            )
        return {
            "mode": self.mode,
            "concepts": concepts,
            "rounds": list(self.rounds),
            "threshold": self.threshold,
            "second_round": self.second_round,
            "book_scope": list(self.book_scope),
            "bridge_rows": [
                {
                    "whole": round(info["whole"], 3),
                    "sub": None if info["sub"] is None else round(info["sub"], 3),
                }
                for info in self.bridge.values()
            ],
            "jev_requests": int(requests_used),
            "jev_request_cap": self.request_cap,
        }


class ConceptRewriter:
    """One rewrite call for the uncovered concepts, with what was found and what is missing."""

    @staticmethod
    def prompt(question: str, items: Sequence[tuple[ConceptState, list[dict[str, Any]]]]) -> str:
        prompts = LibrarySearchPrompts.section("concept_rewriter")
        lines = [
            prompts["intro"],
            prompts["task"],
            prompts["json_only"],
            LibrarySearchPrompts.render(prompts["question"], question=str(question or "")[:1000]),
        ]
        for state, found in items:
            found_text = "; ".join(
                f"{item['title']} p.{item['page']} {('/'.join(item['types']) or '?')} score {item['score']}"
                for item in found
            ) or "nothing"
            used = ", ".join(q for qs in state.queries.values() for q in qs)
            lines.extend(
                [
                    LibrarySearchPrompts.render(prompts["concept"], concept=state.concept),
                    LibrarySearchPrompts.render(
                        prompts["missing_types"],
                        types="、".join(state.missing) or ChunkType.DEFINITION,
                    ),
                    LibrarySearchPrompts.render(prompts["found"], found=found_text),
                    LibrarySearchPrompts.render(prompts["queries_used"], used=used),
                ]
            )
        return "\n".join(lines)

    @staticmethod
    def parse(raw: str, concepts: Sequence[str]) -> dict[str, list[str]]:
        text = str(raw or "").strip()
        fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, flags=re.DOTALL)
        if fenced is not None:
            text = fenced.group(1)
        try:
            payload = json.loads(text)
        except (TypeError, ValueError):
            return {}
        items = payload.get("concepts") if isinstance(payload, dict) else None
        if not isinstance(items, list):
            return {}
        wanted = set(concepts)
        out: dict[str, list[str]] = {}
        for item in items:
            if not isinstance(item, dict) or item.get("concept") not in wanted:
                continue
            queries = [
                " ".join(q.split())[:200]
                for q in item.get("queries") or []
                if isinstance(q, str) and q.strip()
            ]
            out[str(item["concept"])] = queries[: ConceptRoundLimits.REWRITE_QUERIES]
        return out

    @staticmethod
    async def call(
        llm_client: Any, prompt: str, complete_kwargs: Mapping[str, Any], timeout: float
    ) -> tuple[str, dict[str, Any]]:
        """The reply and its usage (unknown values stay ``None``, as in the decomposition call)."""
        return await asyncio.wait_for(
            ConceptDecomposer._call(llm_client, prompt, dict(complete_kwargs)), timeout=timeout
        )

    @staticmethod
    def plan_with_usage(plan: ConceptPlan, usage: Mapping[str, Any] | None, calls: int) -> ConceptPlan:
        """``plan`` with the rewrite call's usage and call count added."""
        if not calls:
            return plan
        if usage is None:
            usage = ConceptDecomposer._usage(None)
        total = ConceptDecomposer._add_usage(
            {
                "input_tokens": plan.input_tokens,
                "output_tokens": plan.output_tokens,
                "cost": plan.cost,
                "usage_recorded": plan.usage_recorded,
            }
            if plan.llm_calls
            else None,
            dict(usage),
        )
        return dataclasses.replace(plan, llm_calls=plan.llm_calls + calls, **total)


class ConceptSeatSelector:
    """One guaranteed seat per covered concept (best sub-question row), at most three per concept."""

    def __init__(
        self,
        *,
        top_k: int,
        covered: Sequence[str],
        sub_scores: Mapping[str, Mapping[Any, float]],
        max_seats: int = ConceptRoundLimits.MAX_SEATS,
        soft_min: float | None = None,
    ) -> None:
        self.limit = max(0, int(top_k))
        self.covered = tuple(covered)
        self.sub_scores = {concept: dict(values) for concept, values in sub_scores.items()}
        self.max_seats = max(1, int(max_seats))
        # Soft seat (1.2): a concept that is not covered still seats its best row when
        # that row's sub-question score is at least ``soft_min``.
        self.soft_min = None if soft_min is None else float(soft_min)

    def _seat_concepts(self) -> list[str]:
        seats = list(self.covered)
        if self.soft_min is not None:
            for concept, scores in self.sub_scores.items():
                if concept not in seats and scores and max(scores.values()) >= self.soft_min:
                    seats.append(concept)
        return seats

    def select(self, ranked: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
        chosen: set[int] = set()
        counts: dict[str, int] = {}
        for concept in self._seat_concepts():
            if len(chosen) >= self.limit:
                break
            scores = self.sub_scores.get(concept, {})
            best: tuple[float, int] | None = None
            for index, item in enumerate(ranked):
                value = scores.get(item.get("_key"))
                if index in chosen or item.get("backfill") or value is None:
                    continue
                if best is None or value > best[0]:
                    best = (value, index)
            if best is not None:
                chosen.add(best[1])
                owner = ranked[best[1]].get("concept") or concept
                counts[owner] = counts.get(owner, 0) + 1
        for index, item in enumerate(ranked):
            if len(chosen) >= self.limit:
                break
            if index in chosen:
                continue
            owner = item.get("concept")
            if owner is not None and counts.get(owner, 0) >= self.max_seats:
                continue
            chosen.add(index)
            if owner is not None:
                counts[owner] = counts.get(owner, 0) + 1
        for index, _item in enumerate(ranked):
            # The per-concept cap never leaves seats empty while eligible rows remain.
            if len(chosen) >= self.limit:
                break
            chosen.add(index)
        return [ranked[index] for index in sorted(chosen)]


__all__ = [
    "ConceptCoverage",
    "ConceptPoolBuilder",
    "ConceptRewriter",
    "ConceptRoundLimits",
    "ConceptSeatSelector",
    "ConceptState",
    "ConceptVariants",
    "SubQuestion",
]
