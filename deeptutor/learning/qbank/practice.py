"""Pick one question-bank item as a practice card, for every caller that poses cards.

``QuestionBankPicker`` is the one place that turns "this knowledge point, this question type, not
the ones already done" into a ``PendingQuestion``. Native ``mastery_quiz`` calls it; the tm path can call the same
class, so both read one question-bank service. The picked question reaches the card as stored: the text, the
options and their order are never rewritten and no model is called here. The solution is read server-side and
only fills the answer key of the pending question.

The store is synchronous, so async callers use ``pick_async`` / ``done_ids_async``, which run the blocking work in
a worker thread (the context variables of the caller, such as the current user, are copied into it).
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass
import re
from typing import Any
import uuid

from deeptutor.learning.models import PendingQuestion
from deeptutor.learning.qbank.service import (
    LIMIT_MAX,
    ORDER_PRIORITY_RANDOM,
    REASON_NO_MATCH,
    REASON_OK,
    ItemView,
    QuestionBankService,
    SelectQuery,
    seen_exercise_ids,
    to_pending_question,
)
from deeptutor.learning.qbank.store import QuestionBankStore

#: ``PendingQuestion.question_type`` -> the bank question types that can fill it (``qb_items.qtype``).
QTYPES_FOR_CARD = {
    "choice": ("choice",),
    "short": ("fill", "calculation", "short"),
    "open": ("essay", "proof", "synthesis", "design"),
}

#: Source kinds held back unless the learner stated that intent.
EXAM_ONLY_KINDS = frozenset({"postgrad_exam"})

REASON_UNUSABLE = "qb_unusable"

_LABEL_NOISE = re.compile(r"[\s()（）.．。、:：]")


@dataclass(frozen=True)
class PickRequest:
    """What to practise. ``kp_labels`` match the bank's knowledge-point labels exactly.

    Difficulty is deliberately not a filter yet; an Elo-based match is planned.
    """

    kp_labels: tuple[str, ...]
    question_type: str = ""
    kb_names: tuple[str, ...] = ()
    exclude_item_ids: frozenset[str] = frozenset()
    #: Exam sources (``postgrad_exam``) are served only when the learner asked for them.
    allow_exam: bool = False
    seed: str = ""


@dataclass(frozen=True)
class PickOutcome:
    """``reason`` is ``ok`` with a ``question``, or one of the select reasons / ``qb_unusable`` without one."""

    reason: str
    question: PendingQuestion | None = None
    item_id: str = ""

    @property
    def found(self) -> bool:
        return self.question is not None


class QuestionBankPicker:
    """Select one bank item and map it to a ``PendingQuestion`` (no model call, no rewriting)."""

    def __init__(self, store_factory: Callable[[], QuestionBankStore] = QuestionBankStore) -> None:
        self._store_factory = store_factory

    def pick(self, request: PickRequest) -> PickOutcome:
        """Blocking; call it from a worker thread when running inside an event loop."""
        if not request.kp_labels:
            return PickOutcome(REASON_NO_MATCH)
        qtypes = QTYPES_FOR_CARD.get(request.question_type, ()) if request.question_type else ()
        if request.question_type and not qtypes:
            raise ValueError(f"unknown question type: {request.question_type!r}")
        store = self._store_factory()
        service = QuestionBankService(store)
        # Exam sources are dropped before ranking and the limit, so a run of them at the top of
        # the order cannot crowd out every servable item.
        result = service.select(
            SelectQuery(
                limit=LIMIT_MAX,
                kb_names=tuple(request.kb_names),
                kp_labels=tuple(request.kp_labels),
                qtypes=tuple(qtypes),
                exclude_source_kinds=() if request.allow_exam else tuple(sorted(EXAM_ONLY_KINDS)),
                exclude_item_ids=tuple(sorted(request.exclude_item_ids)),
                seed=request.seed or uuid.uuid4().hex,
                order=ORDER_PRIORITY_RANDOM,
                annotated_only=True,
            )
        )
        if result.reason != REASON_OK:
            return PickOutcome(result.reason)
        for item in result.items:
            question = self._card_question(item, store.get_solution(item.item_id))
            if question is not None:
                return PickOutcome(REASON_OK, question, item.item_id)
        # Nothing the select returned can be shown as a card.
        return PickOutcome(REASON_UNUSABLE)

    async def pick_async(self, request: PickRequest) -> PickOutcome:
        return await asyncio.to_thread(self.pick, request)

    @staticmethod
    def done_ids(
        learning_store: Any,
        *,
        path_id: str = "",
        user_id: str = "",
        bank: QuestionBankStore | None = None,
    ) -> set[str]:
        """Bank items this learner already did, was shown the answer of, or skipped, on any path (blocking).

        ``seen_exercise_ids`` covers graded and skipped cards and answer exposures; the cards of this path's own
        interaction history are added so a native session without a course record is covered as well.
        """
        seen = seen_exercise_ids(learning_store, user_id=user_id, bank=bank)
        if path_id:
            for interaction in learning_store.list_interactions(path_id, limit=5000):
                question = interaction.question
                for leaf in question.questions or [question]:
                    exercise_id = str(leaf.provenance.get("exercise_id") or "")
                    if exercise_id:
                        seen.add(exercise_id)
        return seen

    @classmethod
    async def done_ids_async(
        cls,
        learning_store: Any,
        *,
        path_id: str = "",
        user_id: str = "",
        bank: QuestionBankStore | None = None,
    ) -> set[str]:
        return await asyncio.to_thread(
            cls.done_ids, learning_store, path_id=path_id, user_id=user_id, bank=bank
        )

    @staticmethod
    def _card_question(item: ItemView, solution: Mapping[str, Any] | None) -> PendingQuestion | None:
        """The card form of ``item``, or ``None`` when it cannot be shown as a card (for example a choice
        question without at least two options)."""
        question = to_pending_question(item, solution)
        if question.question_type != "choice":
            return question
        if len(question.options) < 2 or any(not option.label for option in question.options):
            return None
        # A choice key is stored as the option label; resolve a key written as the option text. A key that
        # matches no option cannot be graded, so the card is practice only.
        key = _LABEL_NOISE.sub("", question.expected_answer).casefold()
        by_label = {_LABEL_NOISE.sub("", o.label).casefold(): o.label for o in question.options}
        by_body = {_LABEL_NOISE.sub("", o.body).casefold(): o.label for o in question.options if o.body}
        label = by_label.get(key) or by_body.get(key) or ""
        if label:
            question.expected_answer = label
        else:
            question.expected_answer = ""
            question.provenance["practice_only"] = True
        question.accepted_answers = []
        return question
