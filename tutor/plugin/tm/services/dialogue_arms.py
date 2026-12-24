"""Which explanation setup a student gets in the dialogue experiment.

Every account gets 对话式讲解 (dialogue tutoring). The experiment compares
planner models, writer models and material sources on the accounts it lists. One valve drives it:
``dialogue_experiment``: ``{"salt": str, "accounts": [user id, ...], "arms": {name:
{"planner_model", "jev", "writer_model", "retrieval", "unrelated_query", "fixture_set"}}}``.
Empty means off.

Assignment is a pure function of the valves and the user id, so it needs no stored state
and every turn of a student lands in the same arm: the listed accounts are ordered by
``sha256(salt + user_id)`` and dealt the arms round-robin, arms in name order. Arm sizes
therefore differ by at most one, and changing the salt reshuffles who gets which arm.

An invalid experiment config never fails a turn: it is logged (field paths and error
types only, never the values, which include user ids) and treated as off.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import re
from typing import Any, Dict, List, Literal, Mapping, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

log = logging.getLogger(__name__)

#: Where a dialogue turn's material comes from: ``normal`` = bridge retrieval;
#: ``off`` = no sources; ``unrelated`` = bridge retrieval with the arm's query;
#: ``fixture`` = controlled local material.
RetrievalMode = Literal["normal", "off", "unrelated", "fixture"]

#: Arm keys that no longer mean anything; a stored config may still carry them.
_RETIRED_KEYS = ("claim_check", "mode")
_logged_retired_keys: set[str] = set()


class ArmConfig(BaseModel):
    """One experiment arm. Empty model ids mean the model registry default."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    planner_model: str = ""
    jev: bool = True
    writer_model: str = ""
    #: Retrieval for this arm's dialogue turns (see :data:`RetrievalMode`).
    retrieval: RetrievalMode = "normal"
    #: The query an ``unrelated`` arm retrieves with; required (non-blank) for that mode.
    unrelated_query: str = ""
    #: Fixture file name stem; required and constrained when retrieval is ``fixture``.
    fixture_set: str = ""

    @model_validator(mode="before")
    @classmethod
    def _ignore_retired_keys(cls, value: Any) -> Any:
        if not isinstance(value, Mapping):
            return value
        for key in _RETIRED_KEYS:
            if key in value and key not in _logged_retired_keys:
                log.info("dialogue_experiment_ignored_key key=%s", key)
                _logged_retired_keys.add(key)
        return {key: item for key, item in value.items() if key not in _RETIRED_KEYS}

    @model_validator(mode="after")
    def _retrieval_needs_configuration(self) -> "ArmConfig":
        if self.retrieval == "unrelated" and not self.unrelated_query.strip():
            raise ValueError("retrieval 'unrelated' needs a non-blank unrelated_query")
        if self.retrieval == "fixture":
            if not self.fixture_set:
                raise ValueError("retrieval 'fixture' needs fixture_set")
            if not re.fullmatch(r"[a-z0-9_-]{1,40}", self.fixture_set):
                raise ValueError("fixture_set must match [a-z0-9_-]{1,40}")
        return self


class DialogueExperiment(BaseModel):
    """Validated ``dialogue_experiment`` valve.

    Unknown keys, an empty salt, no accounts, duplicate or blank account ids, and no arms
    are all rejected: each is more likely a typo than an intended setup, and a silently
    half-applied experiment would bias the comparison.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    salt: str = Field(min_length=1)
    accounts: List[str] = Field(min_length=1)
    arms: Dict[str, ArmConfig] = Field(min_length=1)

    @field_validator("accounts")
    @classmethod
    def _accounts_unique_and_nonblank(cls, value: List[str]) -> List[str]:
        if any(not account.strip() for account in value):
            raise ValueError("blank account id")
        if len(set(value)) != len(value):
            raise ValueError("duplicate account id")
        return value

    @field_validator("arms")
    @classmethod
    def _arm_names_nonblank(cls, value: Dict[str, ArmConfig]) -> Dict[str, ArmConfig]:
        if any(not name.strip() for name in value):
            raise ValueError("blank arm name")
        return value

    def assignments(self) -> Dict[str, str]:
        """``{account: arm name}`` for every listed account (see the module docstring)."""
        ordered = sorted(self.accounts, key=lambda account: (_rank(self.salt, account), account))
        names = sorted(self.arms)
        return {account: names[index % len(names)] for index, account in enumerate(ordered)}


@dataclasses.dataclass(frozen=True)
class EffectiveArm:
    """The setup one turn runs with.

    ``arm`` is the arm name for an account in the experiment and ``""`` otherwise; an
    account outside the experiment gets the core planner prompt, the repeated-question JEV
    check on, normal retrieval and registry-default models.
    """

    arm: str
    planner_model: str = ""
    jev: bool = True
    writer_model: str = ""
    retrieval: RetrievalMode = "normal"
    unrelated_query: str = ""
    fixture_set: str = ""


def parse_experiment(raw: Any) -> Optional[DialogueExperiment]:
    """Validate the ``dialogue_experiment`` valve.

    Args:
        raw: the valve value: a mapping, a JSON object string, or empty (``None``, ``""``,
            ``{}``) for off.

    Returns:
        The validated experiment, or ``None`` when it is off or invalid. An invalid value is
        logged as ``dialogue_experiment_invalid`` with field paths and error types only.
    """
    if raw is None or raw == "" or (isinstance(raw, Mapping) and not raw):
        return None
    data = raw
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except ValueError:
            log.warning("dialogue_experiment_invalid errors=%s", ["(root):json_invalid"])
            return None
    try:
        return DialogueExperiment.model_validate(data)
    except ValidationError as exc:
        # Field paths and error types only: the input values include user ids.
        errors = [
            "%s:%s" % (".".join(str(part) for part in error["loc"]) or "(root)", error["type"])
            for error in exc.errors()
        ]
        log.warning("dialogue_experiment_invalid errors=%s", errors)
        return None


def resolve_arm(valves: Any, user_id: str) -> EffectiveArm:
    """Effective explanation setup for ``user_id`` under ``valves``.

    Args:
        valves: an object with a ``dialogue_experiment`` attribute (``Pipe.Valves``); a missing
            attribute reads as off.
        user_id: the account id the experiment lists accounts by.

    Returns:
        The account's arm when the experiment is valid and lists it; otherwise
        the defaults described on :class:`EffectiveArm`.
    """
    fallback = EffectiveArm(arm="")
    experiment = parse_experiment(getattr(valves, "dialogue_experiment", None))
    if experiment is None:
        return fallback
    name = experiment.assignments().get(str(user_id or ""))
    if name is None:
        return fallback
    arm = experiment.arms[name]
    return EffectiveArm(arm=name, planner_model=arm.planner_model,
                        jev=arm.jev, writer_model=arm.writer_model,
                        retrieval=arm.retrieval, unrelated_query=arm.unrelated_query,
                        fixture_set=arm.fixture_set)


def _rank(salt: str, account: str) -> str:
    return hashlib.sha256((salt + account).encode("utf-8")).hexdigest()


__all__ = [
    "ArmConfig",
    "DialogueExperiment",
    "EffectiveArm",
    "RetrievalMode",
    "parse_experiment",
    "resolve_arm",
]
