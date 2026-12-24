"""Which teaching moves ask the student something."""

from __future__ import annotations

#: Moves the student has to answer.
PRODUCTION_MOVES = frozenset({"probe_gap", "self_explain", "learner_summary", "predict",
                              "complete_step", "near_transfer"})
