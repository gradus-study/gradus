# Modified by the Gradus project, 2026.
"""Test-only stand-in for the question source that used to be ``mastery_quiz``.

Tests that need a question to grade or skip build a ``PendingQuestion``,
register it with the learning service, and mark it awaiting.

This is not product code and must not be imported from ``deeptutor`` itself.
"""

from __future__ import annotations

import asyncio
from itertools import count
import random
from typing import Any

from deeptutor.capabilities.mastery import tools
from deeptutor.capabilities.mastery.choices import (
    canonical_labels,
    has_option_bodies,
    labelled_options,
    option_label_intent,
    parse_options,
    read_option_objects,
    resolve_answer,
)
from deeptutor.core.tool_protocol import ToolResult
from deeptutor.learning import semantic_assessment
from deeptutor.learning.lesson_evidence import LessonUnavailable
from deeptutor.learning.models import PendingQuestion
from deeptutor.learning.policy import find_knowledge_point
from deeptutor.learning.semantic_assessment import AssessmentUnavailable
from deeptutor.learning.service import MasteryInteractionError

# Each registration gets a new id, as the uuid4 the production tool uses would; a fixed id
# would collide with an earlier interaction for the same objective.
_QUESTION_IDS = count(1)


def _normalize_difficulty(raw: Any) -> str:
    value = str(raw or "").strip().lower()
    return value if value in {"easy", "medium", "hard"} else ""


def _normalize_quiz_contract(raw_type: Any, raw_options: Any, expected: str):
    if raw_options is None:
        options = []
    else:
        read = read_option_objects(raw_options)
        if read is not None:
            options, unreadable = read
            if unreadable:
                raise ValueError(f"must each be an option — got {unreadable[0]!r}")
            options = labelled_options(options)
        else:
            if not isinstance(raw_options, (list, tuple)):
                raise ValueError("must be an array")
            if any(not isinstance(option, str) or not option.strip() for option in raw_options):
                raise ValueError("non-empty strings")
            texts = [option.strip() for option in raw_options]
            intended = option_label_intent(texts)
            if intended is not None and set(intended) != canonical_labels(len(intended)):
                raise ValueError("must run A, B, C")
            options = [{"label": label, "body": body} for label, body in parse_options(texts).items()]
    qtype = str(raw_type or "").strip().lower() or ("choice" if options else "short")
    if qtype != "choice":
        if options:
            raise ValueError("options cannot be used")
        return qtype, [], expected
    choice_options = {option["label"]: option["body"] for option in options}
    if len({" ".join(body.split()).casefold() for body in choice_options.values()}) != len(choice_options):
        raise ValueError("same answer")
    if not has_option_bodies(choice_options):
        raise ValueError("full option bodies")
    resolved = resolve_answer(expected, choice_options)
    if not resolved:
        raise ValueError("must match an option")
    return qtype, options, resolved


def _shuffle_choice_options(options, expected, rng):
    if len(options) < 2:
        return options, expected
    expected_body = next(option["body"] for option in options if option["label"] == expected)
    rng.shuffle(options)
    labels = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    remapped = [{"label": labels[index], "body": option["body"]} for index, option in enumerate(options)]
    return remapped, next(option["label"] for option in remapped if option["body"] == expected_body)


async def _build_leaf(kwargs: dict[str, Any], progress: Any, rng: random.Random):
    kp_id = str(kwargs.get("knowledge_point_id") or "").strip()
    question = str(kwargs.get("question") or "").strip()
    expected = str(kwargs.get("expected_answer") or "").strip()
    if not kp_id or not question or not expected:
        return ToolResult(content="register_quiz needs a question and an answer.", success=False)
    try:
        q_type, options, expected = _normalize_quiz_contract(
            kwargs.get("question_type"), kwargs.get("options"), expected
        )
    except ValueError as exc:
        return ToolResult(content=str(exc), success=False)
    if q_type == "choice":
        options, expected = _shuffle_choice_options(options, expected, rng)
    kp, module_id, _ = find_knowledge_point(progress, kp_id)
    if kp is None:
        return ToolResult(content=f"Unknown objective {kp_id!r}.", success=False)
    return PendingQuestion(
        question_id=f"question-{next(_QUESTION_IDS)}",
        knowledge_point_id=kp_id,
        module_id=module_id,
        prompt=question,
        question_type=q_type,
        expected_answer=expected,
        options=options,
        explanation=str(kwargs.get("explanation") or "").strip()[:2000],
        difficulty=_normalize_difficulty(kwargs.get("difficulty")),
    )


async def register_quiz(**kwargs: Any) -> ToolResult:
    """Register one question (or a ``questions`` group) and return the re-presented card result."""
    refusal = tools._wrong_mode_result("mastery_quiz", kwargs)
    if refusal is not None:
        return refusal
    path_id = tools._resolve_path_id(kwargs)
    if not path_id:
        return tools._no_path_result()
    service = tools._new_service()
    progress = tools._load_path(service, path_id)
    if progress is None:
        return tools._no_built_path_result("mastery_quiz")
    rng = random.Random()
    raw_questions = kwargs.get("questions") or None
    underscored = {key: value for key, value in kwargs.items() if key.startswith("_")}
    if raw_questions is None:
        pending = await _build_leaf(kwargs, progress, rng)
        if isinstance(pending, ToolResult):
            return pending
    else:
        leaves = []
        for raw in raw_questions:
            leaf = await _build_leaf({**underscored, **raw}, progress, rng)
            if isinstance(leaf, ToolResult):
                return leaf
            leaves.append(leaf)
        pending = PendingQuestion(
            question_id=f"question-group-{next(_QUESTION_IDS)}",
            knowledge_point_id=leaves[0].knowledge_point_id,
            module_id=leaves[0].module_id,
            prompt=str(kwargs.get("question") or ""),
            question_type="group",
            questions=leaves,
        )
    try:
        await semantic_assessment.bind_questions(service.store, progress, pending.questions or [pending])
    except (AssessmentUnavailable, LessonUnavailable) as exc:
        return ToolResult(content=str(exc), success=False)
    try:
        _progress, interaction, created = service.register_question(
            path_id,
            pending,
            # "resume" only marks a card delivery for the loop; the stand-in always registers.
            pending_action="retain"
            if kwargs.get("pending_action", "retain") == "resume"
            else kwargs.get("pending_action", "retain"),
            replace_question_id=str(kwargs.get("replace_question_id") or ""),
            session_id=tools._resolve_session_id(kwargs),
            turn_id=tools._resolve_turn_id(kwargs),
        )
    except MasteryInteractionError as exc:
        return ToolResult(content=str(exc), success=False)
    await asyncio.to_thread(
        service.mark_question_awaiting,
        path_id,
        interaction_id=interaction.interaction_id,
        session_id=tools._resolve_session_id(kwargs),
        turn_id=tools._resolve_turn_id(kwargs),
    )
    from deeptutor.learning.pending import public_pending_question
    from deeptutor.learning.policy import QUALITATIVE_TYPES
    from deeptutor.learning.question_card import (
        QUESTION_CARD_KEY,
        attempt_number,
        build_question_card,
    )

    pending = interaction.question
    kp, _, _ = find_knowledge_point(_progress, pending.knowledge_point_id)
    card = build_question_card(
        pending,
        objective_name=kp.name if kp is not None and not pending.questions else "",
        attempt=attempt_number(_progress, pending.knowledge_point_id),
    )
    if pending.questions:
        for leaf_card, leaf in zip(card["questions"], pending.questions, strict=True):
            objective, _, _ = find_knowledge_point(_progress, leaf.knowledge_point_id)
            leaf_card["objective"]["name"] = objective.name if objective else ""
            leaf_card["attempt"] = attempt_number(_progress, leaf.knowledge_point_id)
    notice = (
        "The question is on the learner's answer card and this turn ends here. "
        "Their answer arrives as the next message; grade it then with mastery_grade."
        if created else
        "No new question was posed: the learner already has an open question on their card. "
        "This call re-presented that same one; its parameters were ignored."
    )
    if any(
        point is not None and point.type in QUALITATIVE_TYPES
        for point, _, _ in (
            find_knowledge_point(_progress, leaf.knowledge_point_id)
            for leaf in pending.questions or [pending]
        )
    ):
        notice += (
            " The CONCEPT / DESIGN objectives in this practice are gated by graded "
            "answers like any other. mastery_assess on them gives the learner feedback "
            "on an explanation but never opens the gate."
        )
    end_turn = kwargs.get("_end_turn_on_card")
    if callable(end_turn):
        end_turn()
    return ToolResult(
        content=notice,
        metadata={
            "mastery_quiz": {
                "status": "registered" if created else "already_pending",
                "path_revision": _progress.version,
                "knowledge_point_id": pending.knowledge_point_id,
                "question_id": pending.question_id,
                "pending_question": public_pending_question(pending).to_dict(),
            },
            QUESTION_CARD_KEY: card,
        },
    )


def bank_quiz_definition():
    """The tool schema a bank-backed ``mastery_quiz`` will expose (test stand-in).

    Loop tests that script a model calling ``mastery_quiz`` with a question contract use this
    schema so their arguments are not filtered out; registration goes through ``register_quiz``.
    """
    from deeptutor.core.tool_protocol import ToolDefinition, ToolParameter

    leaf = [
        ToolParameter(name="knowledge_point_id", type="string", required=False),
        ToolParameter(name="question", type="string", required=False),
        ToolParameter(name="expected_answer", type="string", required=False, sensitive=True),
        ToolParameter(name="question_type", type="string", required=False),
        ToolParameter(name="options", type="array", required=False, items={"type": "object"}),
        ToolParameter(name="explanation", type="string", required=False, sensitive=True),
        ToolParameter(name="difficulty", type="string", required=False),
    ]
    extra = [
        ToolParameter(name="questions", type="array", required=False, sensitive=True,
                      items={"type": "object"}),
        ToolParameter(name="pending_action", type="string", required=False,
                      enum=["retain", "replace", "resume"]),
        ToolParameter(name="resume_question_id", type="string", required=False),
        ToolParameter(name="replace_question_id", type="string", required=False),
        ToolParameter(name="replacement_request", type="string", required=False),
    ]
    return ToolDefinition(
        name="mastery_quiz",
        description="Register a synthetic question for grading and skipping tests.",
        parameters=[*leaf, *extra],
    )
