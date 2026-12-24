"""Select questions from the bank, without answers, and map one to a ``PendingQuestion``.

``QuestionBankService.select`` is a pure SQL query plus a deterministic ordering: no network, no model. Which items
the learner already did is the caller's business (``seen_exercise_ids`` reads the learner's own store and the
result is passed in as ``exclude_item_ids``); the bank never reads personal data. Solutions never appear in a
``SelectResult``; they are fetched server-side with ``QuestionBankStore.get_solution`` and handed to
``to_pending_question``.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
import hashlib
import json
import logging
from typing import Any
import unicodedata
import uuid

from deeptutor.access import knowledge as knowledge_access
from deeptutor.core.errors import AccessError
from deeptutor.learning.models import PendingOption, PendingQuestion
from deeptutor.learning.qbank.store import QuestionBankStore, effective_attribution, natural_key

logger = logging.getLogger(__name__)

REASON_OK = "ok"
REASON_NOT_IMPORTED = "qb_source_not_imported"
REASON_NO_MATCH = "qb_no_match"
REASON_EXHAUSTED = "qb_exhausted"

ORDER_PRIORITY_RANDOM = "priority_random"
ORDER_BOOK = "book_order"
LIMIT_MIN, LIMIT_MAX = 1, 50

#: Source priority (textbook first); kinds outside the list (workbook) rank after it.
SOURCE_RANK = {"textbook": 0, "companion": 1, "third_party": 2, "final_exam": 3, "postgrad_exam": 4}
_OTHER_RANK = len(SOURCE_RANK)

#: Question type -> PendingQuestion.question_type.
PENDING_TYPE = {
    "choice": "choice",
    "fill": "short",
    "calculation": "short",
    "short": "short",
    "essay": "open",
    "proof": "open",
    "synthesis": "open",
    "design": "open",
}

#: Question type -> the grader route a picked card carries. ``calculation``
#: exercises usually ask for a quantity and get the unit-aware numeric route;
#: ``fill``/``short`` stay deterministic and defer the rest to JEV.
GRADING_ROUTE = {
    "choice": "exact",
    "fill": "exact",
    "calculation": "numeric",
    "short": "exact",
    "essay": "essay",
    "proof": "proof",
    "synthesis": "essay",
    "design": "essay",
}


@dataclass(frozen=True)
class SelectQuery:
    limit: int
    kb_names: tuple[str, ...] = ()
    document_keys: tuple[str, ...] = ()
    chapter_keys: tuple[str, ...] = ()
    kp_labels: tuple[str, ...] = ()
    qtypes: tuple[str, ...] = ()
    difficulty: str | None = None
    kinds: tuple[str, ...] = ("exercise",)
    gradable_only: bool = False
    exclude_item_ids: tuple[str, ...] = ()
    allow_repeat: bool = False
    seed: str = ""
    order: str = ORDER_PRIORITY_RANDOM
    # Exact match after ``normalize_label``; empty means no filter. ``offset`` pages the ordered matches.
    number_labels: tuple[str, ...] = ()
    chapter_labels: tuple[str, ...] = ()
    offset: int = 0
    annotated_only: bool = False
    # Source kinds left out before ranking and the limit (for example exam sources the learner did not ask for).
    exclude_source_kinds: tuple[str, ...] = ()


def normalize_label(value: str) -> str:
    """Label comparison form: NFKC, case-folded, whitespace collapsed, trailing periods ignored."""
    text = " ".join(unicodedata.normalize("NFKC", str(value)).split()).casefold()
    return text.rstrip(".。").rstrip()


@dataclass(frozen=True)
class ItemView:
    """One item as a client may see it. Deliberately has no answer, explanation or solution field."""

    item_id: str
    source_id: str
    source_kind: str
    source_name: str
    kb_name: str | None
    document_key: str | None
    chapter_key: str
    chapter_label: str
    number_label: str
    ordinal: int
    stem: str
    options: list[dict[str, str]]
    qtype: str
    is_proof: bool
    verifiability: str
    difficulty: str | None
    answer_status: str
    gradable: bool
    kp_labels: list[str] = field(default_factory=list)
    attribution: str = ""
    practice_level: str | None = None
    practice_kind: str | None = None


@dataclass(frozen=True)
class SelectResult:
    items: list[ItemView]
    total: int
    reason: str


class QuestionBankService:
    def __init__(self, store: QuestionBankStore) -> None:
        self._store = store
        self._answer_books_cache: set[tuple[str, str]] | None = None

    def _answer_books(self) -> set[tuple[str, str]]:
        """Registered answer books, read once per service instance (one instance serves one request)."""
        if self._answer_books_cache is None:
            self._answer_books_cache = self._store.solution_documents()
        return self._answer_books_cache

    def select(self, query: SelectQuery) -> SelectResult:
        if not LIMIT_MIN <= int(query.limit) <= LIMIT_MAX:
            raise ValueError(f"limit must be between {LIMIT_MIN} and {LIMIT_MAX}")
        if query.order not in (ORDER_PRIORITY_RANDOM, ORDER_BOOK):
            raise ValueError(f"unknown order: {query.order!r}")

        sources = self._visible_sources(query)
        if not sources:
            return SelectResult([], 0, REASON_NOT_IMPORTED)
        rows = self._store.query_items(
            source_ids=[s["source_id"] for s in sources],
            document_keys=tuple(query.document_keys),
            chapter_prefixes=tuple(query.chapter_keys),
            kp_labels=tuple(query.kp_labels),
            qtypes=tuple(query.qtypes),
            difficulty=query.difficulty,
            kinds=tuple(query.kinds),
            gradable_only=query.gradable_only,
            annotated_only=query.annotated_only,
        )
        rows = self._filter_labels(self._without_solution_documents(rows), query)
        if query.exclude_source_kinds:
            rows = [r for r in rows if r["source_kind"] not in set(query.exclude_source_kinds)]
        if not rows:
            return SelectResult([], 0, REASON_NO_MATCH)
        if not query.allow_repeat and query.exclude_item_ids:
            excluded = set(query.exclude_item_ids)
            remaining = [row for row in rows if row["item_id"] not in excluded]
            if not remaining:
                return SelectResult([], 0, REASON_EXHAUSTED)
            rows = remaining

        rows.sort(key=self._sort_key(query))
        start = max(int(query.offset), 0)
        page_ids = [row["item_id"] for row in rows[start : start + int(query.limit)]]
        full = {row["item_id"]: row for row in self._store.fetch_items(page_ids)}
        labels = self._store.kp_labels_for(page_ids)
        return SelectResult([_view(full[i], labels.get(i, [])) for i in page_ids], len(rows), REASON_OK)

    def _without_solution_documents(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Drop items that sit in a registered answer book: a solution document never serves items."""
        answer_books = self._answer_books()
        if not answer_books:
            return rows
        return [r for r in rows if (str(r.get("kb_name") or ""), str(r.get("document_key") or "")) not in answer_books]

    @staticmethod
    def _filter_labels(rows: list[dict[str, Any]], query: SelectQuery) -> list[dict[str, Any]]:
        numbers = {normalize_label(v) for v in query.number_labels}
        chapters = {normalize_label(v) for v in query.chapter_labels}
        if numbers:
            rows = [r for r in rows if normalize_label(r["number_label"]) in numbers]
        if chapters:
            rows = [r for r in rows if normalize_label(r["chapter_label"]) in chapters]
        return rows

    def _visible_sources(self, query: SelectQuery) -> list[dict[str, Any]]:
        """Enabled sources with an active item that the current user may see (and that ``kb_names`` allows).

        A source whose own book is registered as another source's answer book is never visible.
        """
        wanted = set(query.kb_names)
        verdicts: dict[str, bool] = {}
        answer_books = self._answer_books()
        out: list[dict[str, Any]] = []
        for source in self._store.importable_sources():
            kb_name = source["kb_name"]
            if (str(kb_name or ""), str(source["document_key"] or "")) in answer_books:
                continue
            if kb_name:
                if wanted and kb_name not in wanted:
                    continue
                if kb_name not in verdicts:
                    verdicts[kb_name] = _kb_visible(kb_name)
                if not verdicts[kb_name]:
                    continue
            elif wanted:
                continue
            out.append(source)
        return out

    @staticmethod
    def _sort_key(query: SelectQuery) -> Callable[[Mapping[str, Any]], tuple]:
        if query.order == ORDER_BOOK:
            return lambda r: (
                SOURCE_RANK.get(r["source_kind"], _OTHER_RANK),
                r["source_id"],
                natural_key(r["chapter_key"]),
                r["ordinal"],
                r["item_id"],
            )
        seed = query.seed
        return lambda r: (
            SOURCE_RANK.get(r["source_kind"], _OTHER_RANK),
            hashlib.sha256(f"{seed}|{r['item_id']}".encode()).hexdigest(),
        )


def _kb_visible(kb_name: str) -> bool:
    # Looked up as a module attribute at call time. Any failure means the knowledge base is invisible; an access
    # refusal is the normal case, anything else is logged so a broken resolver does not hide silently.
    try:
        knowledge_access.resolve_kb(kb_name)
    except AccessError:
        return False
    except Exception:
        logger.warning("question bank: resolving knowledge base %r failed; treating it as invisible", kb_name, exc_info=True)
        return False
    return True


def _view(row: Mapping[str, Any], kp_labels: list[str]) -> ItemView:
    return ItemView(
        item_id=row["item_id"],
        source_id=row["source_id"],
        source_kind=row["source_kind"],
        source_name=row["source_name"],
        kb_name=row["kb_name"],
        document_key=row["document_key"],
        chapter_key=row["chapter_key"],
        chapter_label=row["chapter_label"],
        number_label=row["number_label"],
        ordinal=row["ordinal"],
        stem=row["stem"],
        options=json.loads(row["options_json"] or "[]"),
        qtype=row["qtype"],
        is_proof=bool(row["is_proof"]),
        verifiability=row["verifiability"],
        difficulty=row["difficulty"],
        answer_status=row["answer_status"],
        gradable=bool(row["gradable"]),
        kp_labels=list(kp_labels),
        attribution=effective_attribution(row["source_name"], row["source_attribution"], row["source_edition"]),
        practice_level=row.get("practice_level"),
        practice_kind=row.get("practice_kind"),
    )


def to_pending_question(item: ItemView, solution: Mapping[str, Any] | None = None) -> PendingQuestion:
    """Map a selected item (and, server-side, its solution) to a ``PendingQuestion``.

    The expected answer comes only from ``solution``; with none it is empty. The caller sets the knowledge point
    and module of the path the card belongs to.
    """
    pending_type = PENDING_TYPE.get(item.qtype, "short")
    solution = solution or {}
    final = str(solution.get("final_answer") or "")
    worked = str(solution.get("text") or "").strip()
    accepted = [str(a) for a in solution.get("accepted_answers") or [] if str(a)]
    if final and final not in accepted:
        accepted.insert(0, final)
    provenance: dict[str, Any] = {
        "exercise_id": item.item_id,
        "source_type": item.source_kind,
        "book": item.source_name,
        "attribution": item.attribution,
        "chapter": item.chapter_label,
        "number_label": item.number_label,
        "answer_status": item.answer_status,
        "verifiability": item.verifiability,
    }
    route = "proof" if item.is_proof else GRADING_ROUTE.get(item.qtype)
    # An essay or proof is scored against its worked solution, not merely the
    # final line; a proof with no worked reference has no steps to grade.
    if route == "proof":
        reference = worked
    elif route == "essay":
        reference = worked or final
    else:
        reference = final
    # Open cards count only when the bank stored a worked solution. The final
    # answer alone is not enough to score an explanation point by point.
    if not item.gradable or not solution or (pending_type == "open" and not worked):
        provenance["practice_only"] = True
    options = (
        [PendingOption(label=str(o.get("label", "")), body=str(o.get("body", ""))) for o in item.options]
        if pending_type == "choice"
        else []
    )
    return PendingQuestion(
        question_id=f"qb-{uuid.uuid4().hex[:16]}",
        knowledge_point_id="",
        prompt=item.stem,
        question_type=pending_type,
        expected_answer=reference,
        accepted_answers=accepted,
        options=options,
        explanation=str(solution.get("text") or ""),
        difficulty=item.difficulty or "",
        provenance=provenance,
        grading_profile={"version": 1, "route": route} if route else {},
    )


def seen_exercise_ids(
    mastery_store: Any,
    path_id: str | None = None,
    *,
    user_id: str = "",
    bank: Any = None,
) -> set[str]:
    """Exercise ids not to serve this learner again as new cards.

    - Items the learner already did (``tm_attempt_meta``): on ``path_id``, or on every path when it is empty.
    - Items whose answer the tutor showed (``answer_shown``), on every path and session, including chat turns
      without a path and failed, cancelled or superseded turns (``tm_answer_exposures``).
    - Items of chapters whose answers the learner saw (``chapter_answers_seen``), when ``bank`` (the
      ``QuestionBankStore``) is given to resolve the chapters.

    ``mastery_store`` is the learner's own store; ``user_id`` also leaves out rows recorded for another user.
    """
    from deeptutor.learning.service import LearningService

    seen, chapters = LearningService(mastery_store).seen_exercises(
        path_id=path_id or "", user_id=user_id
    )
    if chapters and bank is not None:
        seen |= bank.item_ids_in_chapters(sorted(chapters))
    return seen
