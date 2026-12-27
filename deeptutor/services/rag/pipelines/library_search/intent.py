"""Validated teaching intent passed to the ``library_search`` retrieval pipeline."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
import re
from typing import Any


class ChunkType:
    """Canonical Chinese labels for retrievable textbook chunk types."""

    DEFINITION = "定义"
    THEOREM_STATEMENT = "定理陈述"
    PROOF = "证明"
    EXAMPLE = "例题"
    APPLICATION = "应用"
    EXERCISE = "习题"
    FIGURE = "图表/插图"
    OTHER = "其他"

    ALL = (
        DEFINITION,
        THEOREM_STATEMENT,
        PROOF,
        EXAMPLE,
        APPLICATION,
        EXERCISE,
        FIGURE,
        OTHER,
    )

    @classmethod
    def is_valid(cls, label: object) -> bool:
        return isinstance(label, str) and label in cls.ALL


class IntentError(ValueError):
    """A retrieval intent does not satisfy the public wire contract."""


@dataclass(frozen=True, slots=True)
class RetrievalIntent:
    """Immutable, validated retrieval intent shared across the bridge.

    Pipeline authority = this dataclass (semantics: ``intent_id`` pattern, closed ``required_types``,
    de-duplication, stripping). Schema/wire authority =
    ``deeptutor.adapters.tm_service.intent_wire.RetrievalIntentWire`` (shape only).
    """

    intent_id: str
    intent_text: str = ""
    required_types: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if (
            not isinstance(self.intent_id, str)
            or not self.intent_id
            or len(self.intent_id) > 64
            or re.fullmatch(r"[a-z0-9_]+", self.intent_id) is None
        ):
            raise IntentError("intent_id must match [a-z0-9_]+ and be at most 64 characters")
        if not isinstance(self.intent_text, str):
            raise IntentError("intent_text must be a string")
        intent_text = self.intent_text.strip()
        if len(intent_text) > 400:
            raise IntentError("intent_text must be at most 400 characters")
        if not isinstance(self.required_types, tuple):
            raise IntentError("required_types must be a tuple")

        unique_types: list[str] = []
        for label in self.required_types:
            if not ChunkType.is_valid(label):
                raise IntentError("required_types contains an unsupported chunk type")
            if label not in unique_types:
                unique_types.append(label)

        object.__setattr__(self, "intent_text", intent_text)
        object.__setattr__(self, "required_types", tuple(unique_types))

    @classmethod
    def from_mapping(cls, obj: object) -> "RetrievalIntent":
        """Build an intent from the JSON object accepted by the bridge."""

        if not isinstance(obj, dict):
            raise IntentError("intent must be an object")
        allowed = {"intent_id", "intent_text", "required_types"}
        unknown = set(obj) - allowed
        if unknown:
            raise IntentError("intent contains unsupported fields")

        intent_id = obj.get("intent_id")
        intent_text = obj.get("intent_text", "")
        required_types = obj.get("required_types", [])
        if not isinstance(intent_id, str):
            raise IntentError("intent_id must be a string")
        if not isinstance(intent_text, str):
            raise IntentError("intent_text must be a string")
        if not isinstance(required_types, list):
            raise IntentError("required_types must be a list")
        if any(not isinstance(label, str) for label in required_types):
            raise IntentError("required_types items must be strings")

        return cls(
            intent_id=intent_id,
            intent_text=intent_text,
            required_types=tuple(required_types),
        )

    @property
    def is_unconstrained(self) -> bool:
        return not self.required_types

    def to_public(self) -> dict[str, Any]:
        return {
            "intent_id": self.intent_id,
            "intent_text": self.intent_text,
            "required_types": list(self.required_types),
        }


# The single table of type groups whose members satisfy one
# another at Q-GATE. Extending it is a product decision; add groups here only.
TYPE_UNION_GROUPS: dict[str, frozenset[str]] = {
    "example_application": frozenset({ChunkType.EXAMPLE, ChunkType.APPLICATION}),
}


def _clean_labels(values: Iterable[Any] | None) -> list[str]:
    return [str(value) for value in values or () if isinstance(value, str) and value]


def match_required_type(
    labels: Iterable[Any] | None,
    required_types: Iterable[Any] | None,
) -> dict[str, Any] | None:
    """Return how ``labels`` satisfy ``required_types``, or ``None``.

    A direct label match wins over a match through ``TYPE_UNION_GROUPS``.
    """
    label_list = _clean_labels(labels)
    required = _clean_labels(required_types)
    if not required:
        return None
    for label in label_list:
        if label in required:
            return {"label": label, "required": label, "group": None}
    for label in label_list:
        for wanted in required:
            for group, members in TYPE_UNION_GROUPS.items():
                if label in members and wanted in members:
                    return {"label": label, "required": wanted, "group": group}
    return None


def type_fit(
    labels: Iterable[Any] | None,
    required_types: Iterable[Any] | None,
) -> int:
    """2 for a direct type match, 1 for a union-group match, 0 otherwise."""
    matched = match_required_type(labels, required_types)
    if matched is None:
        return 0
    return 2 if matched["group"] is None else 1


__all__ = [
    "ChunkType",
    "IntentError",
    "RetrievalIntent",
    "TYPE_UNION_GROUPS",
    "match_required_type",
    "type_fit",
]
