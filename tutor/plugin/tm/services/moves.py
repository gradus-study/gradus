"""Teaching-move vocabulary (``d44.v2``).

Pure data, no imports from the rest of the package: the service contract module loads this
file by path to publish the vocabulary as the ``x-move-vocab`` annotation of ``tm.learning_event.v3``.

The vocabulary is append-only. ``d44.v2`` is ``d44.v1`` (16 moves) plus two production moves,
``complete_step`` and ``near_transfer``. New events name ``d44.v2``; every ``d44.v1`` move, event and blueprint
still reads and validates unchanged. Subtypes exist only for ``explain_concept`` and ``explain_method``.
"""

from __future__ import annotations

from typing import Dict, Tuple

MOVE_VOCAB_VERSION = "d44.v2"

#: ``d44.v1`` (frozen): move -> phase.
MOVES_D44_V1: Dict[str, str] = {
    "activate_prior": "forethought",
    "clarify_goal": "forethought",
    "predict": "forethought",
    "plan_strategy": "forethought",
    "explain_concept": "performance",
    "explain_method": "performance",
    "think_aloud_demo": "performance",
    "give_hint": "performance",
    "probe_gap": "performance",
    "self_explain": "performance",
    "feedback_correct": "performance",
    "switch_representation": "performance",
    "classify_error": "reflection",
    "compare_before_after": "reflection",
    "learner_summary": "reflection",
    "plan_next": "reflection",
}

#: ``d44.v2`` (current): ``d44.v1`` plus two production moves. Both ask the learner to produce a gradable
#: answer, so they obey the turn skeleton (at most one production move per turn, last, gradable).
MOVES: Dict[str, str] = {
    **MOVES_D44_V1,
    "complete_step": "performance",
    "near_transfer": "performance",
}

#: Every published vocabulary, keyed by version. Served as ``x-move-vocab``; ``d44.v1`` stays readable.
MOVE_VOCAB_VERSIONS: Dict[str, Dict[str, str]] = {
    "d44.v1": MOVES_D44_V1,
    "d44.v2": MOVES,
}

#: move -> allowed subtypes (only two moves have any)
MOVE_SUBTYPES: Dict[str, Tuple[str, ...]] = {
    "explain_concept": (
        "definition_breakdown", "mechanism", "boundary_counterexample", "contrast", "connect_prior",
    ),
    "explain_method": ("applicability", "steps", "rationale", "common_misuse", "variation_transfer"),
}

#: Validator vocabulary (``d45.v2``), published as ``x-validator-codes`` by the service contract.
#: Kept here, next to the move vocabulary, because the contract module loads this file by path.
#:
#: The numbering skips V3. No stored conversation carries that code, so it has no alias and
#: ``d45.v1`` is not published next to ``d45.v2``.
VALIDATOR_VERSION = "d45.v2"
NO_WAIT_AFTER_QUESTION_CODE = "v4_no_wait_after_question"
VALIDATOR_CODES: Tuple[str, ...] = (
    "v1_not_in_candidates",
    "v2_no_attempt_evidence",
    NO_WAIT_AFTER_QUESTION_CODE,
    "v5_too_many_moves",
    "v6_reflection_to_forethought",
    "v7_too_many_productions",
)
