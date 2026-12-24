"""Producer-side check of an outline before it is sent to tm-service (``mastery_snapshot.v3``).

Every node of a path must carry ``kind`` and ``weight`` and the prerequisite graph must be valid:
no duplicate id, no self reference, no dangling reference, no cycle. A path that fails is ``replan_required``:
it sends no snapshot and the learner is asked to re-plan it (planner fields contract, sections 2 and 5).

Problem codes carry node ids only, never names or other learner content.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from deeptutor.learning.models import (
    KnowledgeKind,
    KnowledgePoint,
    KnowledgeWeight,
    LearningModule,
)


@dataclass(frozen=True)
class ParsedFields:
    """``kind`` / ``weight`` read from one model- or client-written node.

    ``values`` holds the parsed enum (or ``None``); ``missing`` the names that were absent or empty;
    ``invalid`` the names whose value is outside the enum. Nothing is repaired or defaulted: a model-written
    node that is not ``complete`` is refused and the model asked again; a node written by the learner or imported
    is classified on save (``OutlineClassifier``).
    """

    values: dict[str, Enum | None] = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)
    invalid: list[str] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return not self.missing and not self.invalid

    def error(self) -> str:
        """One sentence for the model: which fields are missing or wrong and the allowed values."""
        allowed = "; ".join(
            f"{name}: {'|'.join(OutlineFields.allowed(name))}" for name in [*self.missing, *self.invalid]
        )
        return f"kind and weight are required, each one of the allowed values ({allowed})"


class OutlineFields:
    """The outline structure fields every node carries (planner fields contract, section 2.2)."""

    ENUMS: dict[str, type[Enum]] = {
        "kind": KnowledgeKind,
        "weight": KnowledgeWeight,
    }

    @classmethod
    def allowed(cls, name: str) -> list[str]:
        return [member.value for member in cls.ENUMS[name]]

    @classmethod
    def parse(cls, raw: Any) -> ParsedFields:
        source: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
        values: dict[str, Enum | None] = {}
        missing: list[str] = []
        invalid: list[str] = []
        for name, enum in cls.ENUMS.items():
            text = str(source.get(name) or "").strip().lower()
            if not text:
                values[name] = None
                missing.append(name)
                continue
            try:
                values[name] = enum(text)
            except ValueError:
                values[name] = None
                invalid.append(name)
        return ParsedFields(values, missing, invalid)

    @classmethod
    def tool_properties(cls) -> dict[str, dict[str, Any]]:
        """JSON-schema properties of the structure fields for the outline tool definitions."""
        return {name: {"type": "string", "enum": cls.allowed(name)} for name in cls.ENUMS}


class OutlineGraph:
    """Validation and derived edges of the knowledge points of one path."""

    #: Codes listed per path; the rest is only counted.
    MAX_REASONS = 20
    #: ``conclusion`` length bound of the snapshot contract.
    MAX_CONCLUSION = 120

    @staticmethod
    def points(modules: Iterable[LearningModule]) -> list[KnowledgePoint]:
        return [point for module in modules for point in module.knowledge_points]

    @staticmethod
    def requires(point: KnowledgePoint) -> list[str]:
        """``prerequisite_ids`` without repeats, in order: the wire ``requires`` (``uniqueItems``)."""
        return list(dict.fromkeys(str(ref) for ref in point.prerequisite_ids))

    @classmethod
    def problems(cls, modules: Iterable[LearningModule]) -> list[str]:
        """Codes of every reason this outline cannot be sent; empty means it can."""
        points = cls.points(modules)
        codes: list[str] = []
        known = {point.id for point in points}
        if len(known) != len(points):
            codes.append("duplicate_id")
        for point in points:
            if point.kind is None or point.weight is None:
                codes.append(f"fields_missing:{point.id}")
            for ref in cls.requires(point):
                if ref == point.id:
                    codes.append(f"requires_self:{point.id}")
                elif ref not in known:
                    codes.append(f"requires_dangling:{point.id}")
        if cls._has_cycle(points):
            codes.append("requires_cycle")
        return list(dict.fromkeys(codes))[: cls.MAX_REASONS]

    @classmethod
    def next_needs(cls, points: list[KnowledgePoint]) -> dict[str, list[dict[str, str]]]:
        """What each node's successors need from it, derived from their ``requires``.

        A successor ``Y`` of ``X`` is a node with ``X`` in its ``requires``. The conclusion is the name of
        ``X`` (what ``Y`` relies on), cut to the contract length. A node nobody requires maps to ``[]``.
        """
        needs: dict[str, list[dict[str, str]]] = {point.id: [] for point in points}
        names = {point.id: point.name for point in points}
        for successor in points:
            for ref in cls.requires(successor):
                if ref in needs and ref != successor.id:
                    conclusion = (names[ref].strip() or ref)[: cls.MAX_CONCLUSION]
                    needs[ref].append({"kp_id": successor.id, "conclusion": conclusion})
        return needs

    @classmethod
    def _has_cycle(cls, points: list[KnowledgePoint]) -> bool:
        """Iterative three-colour depth-first search over ``requires`` edges between known ids."""
        known = {point.id for point in points}
        edges: dict[str, list[str]] = {
            point.id: [ref for ref in cls.requires(point) if ref in known and ref != point.id]
            for point in points
        }
        state: dict[str, int] = {}
        for root in edges:
            if state.get(root):
                continue
            state[root] = 1
            stack: list[tuple[str, Any]] = [(root, iter(edges[root]))]
            while stack:
                node, children = stack[-1]
                for child in children:
                    if state.get(child) == 1:
                        return True
                    if not state.get(child):
                        state[child] = 1
                        stack.append((child, iter(edges[child])))
                        break
                else:
                    state[node] = 2
                    stack.pop()
        return False


__all__ = ["OutlineGraph"]
