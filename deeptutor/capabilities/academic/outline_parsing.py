# Modified by the Gradus project, 2026.
"""Parse model-designed course outlines into learning engine models."""

from __future__ import annotations

import re
from typing import Any

from deeptutor.learning.models import KnowledgePoint, KnowledgeType, LearningModule
from deeptutor.learning.objective_relations import RelationRefs, normalize_refs
from deeptutor.learning.outline_graph import OutlineFields
from deeptutor.learning.point_objective import PointObjective

_ALLOWED_KP_TYPES = {t.value for t in KnowledgeType}
_BUILD_SHAPE_ERROR = (
    "mastery_build could not read any objective. Send modules as "
    '\'modules\': [{"name": "<module>", "knowledge_points": '
    '[{"name": "<objective>", "type": "memory|procedure|concept|design"}]}] '
    "— every knowledge point needs a name of at least two characters."
)

# Ordered by how well each key names the thing for a learner: a real name
# first, a description only when there is nothing better, the raw id last.
_KP_NAME_KEYS = ("name", "title", "label", "objective", "topic", "description", "id")
_MODULE_NAME_KEYS = ("name", "title", "label", "module", "id")
_KP_LIST_KEYS = ("knowledge_points", "objectives", "points", "items")
#: Where a module's one-sentence purpose may arrive. ``objective`` is what the
#: schema asks for; the rest are the substitutions models actually make. Kept
#: in the same spirit as ``_MODULE_NAME_KEYS`` — read the meaning, not the key.
_MODULE_OBJECTIVE_KEYS = ("objective", "goal", "purpose", "summary", "description")
#: One sentence, matching ``topic_generation._MAX_MODULE_OBJECTIVE``.
_MAX_MODULE_OBJECTIVE = 300
#: Waypoints one module may hold, matching
#: ``topic_generation._MAX_OBJECTIVES_PER_MODULE``. A module the tutor keeps
#: adding to stops being a module.
_MAX_POINTS_PER_MODULE = 7


def _humanized(value: str) -> str:
    """Turn an identifier-shaped name into a readable one.

    Models that answer with ``{"id": "concept_framework"}`` mean the words,
    not the key. Only reshape when the value really looks like an ASCII
    identifier — CJK names carry no separators and must survive untouched.
    """
    if " " in value or not value.isascii():
        return value
    if "_" not in value and "-" not in value:
        return value
    return re.sub(r"[_-]+", " ", value).strip().title()


def _display_name(raw: Any, keys: tuple[str, ...]) -> str:
    """First readable name *raw* offers under *keys*, or ``""``."""
    if isinstance(raw, str):
        return _humanized(raw.strip())[:200]
    if not isinstance(raw, dict):
        return ""
    for key in keys:
        value = raw.get(key)
        if isinstance(value, str) and value.strip():
            return _humanized(value.strip())[:200]
    return ""


def _module_objective(raw: Any) -> str:
    """The module's stated purpose, or ``""`` when it declared none.

    Optional by design: an outline built before objectives existed, or by a
    model that ignored the field, must still produce a usable module.
    """
    if not isinstance(raw, dict):
        return ""
    for key in _MODULE_OBJECTIVE_KEYS:
        value = raw.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:_MAX_MODULE_OBJECTIVE]
    return ""


def _raw_knowledge_points(raw: dict[str, Any]) -> list[Any] | None:
    """The knowledge-point list *raw* declares, or ``None`` if it declares none."""
    for key in _KP_LIST_KEYS:
        value = raw.get(key)
        if isinstance(value, list):
            return value
    return None


def _normalized_module_tree(
    raw_modules: Any, fallback_module_name: str
) -> list[tuple[str, str, list[Any]]]:
    """Reduce whatever the model emitted to ``[(name, objective, knowledge points)]``.

    The tool schema asks for ``[{name, knowledge_points: [{name, type}]}]``, but
    DeepTutor runs on whatever model the learner brings, and smaller ones
    routinely answer with ``objectives`` instead of ``modules``, ``title``
    instead of ``name``, bare strings instead of knowledge-point objects, or a
    flat objective list with no module layer at all (#1019). Every one of those
    used to be dropped silently, leaving an empty path and no error the learner
    could see. Read the meaning instead of rejecting the shape.
    """
    if isinstance(raw_modules, dict):
        for key in ("modules", *_KP_LIST_KEYS):
            value = raw_modules.get(key)
            if isinstance(value, list):
                raw_modules = value
                break
    if not isinstance(raw_modules, list):
        return []

    entries: list[tuple[str, str, list[Any]]] = []
    flat: list[Any] = []
    for raw in raw_modules:
        nested = _raw_knowledge_points(raw) if isinstance(raw, dict) else None
        if nested:
            entries.append((_display_name(raw, _MODULE_NAME_KEYS), _module_objective(raw), nested))
        elif nested is None:
            flat.append(raw)
    if flat:
        entries.append((fallback_module_name, "", flat))
    return entries


def _parse_modules_with_refs(
    raw_modules: Any, path_id: str, offset: int, fallback_module_name: str = ""
) -> tuple[list[LearningModule], dict[str, RelationRefs], str | None]:
    """Validate the model-designed module tree into engine models.

    Ids are generated server-side (``<path>_m<i>_kp<j>``) so the model never
    controls storage keys; unknown knowledge types fall back to 'concept'.
    """
    entries = _normalized_module_tree(raw_modules, fallback_module_name or "Objectives")
    if not entries:
        return [], {}, _BUILD_SHAPE_ERROR
    field_errors: list[str] = []
    for _module_name, _objective, raw_points in entries:
        for raw_point in raw_points:
            point_name = _display_name(raw_point, _KP_NAME_KEYS)
            if len(point_name) < 2:
                continue
            parsed = OutlineFields.parse(raw_point)
            if not parsed.complete:
                field_errors.append(f"Knowledge point {point_name!r}: {parsed.error()}.")
    if field_errors:
        return [], {}, "\n".join(field_errors)
    modules: list[LearningModule] = []
    relation_refs: dict[str, RelationRefs] = {}
    for i, (raw_name, raw_objective, raw_kps) in enumerate(entries):
        index = offset + len(modules)
        module_id = f"{path_id}_m{index}"
        name = raw_name or fallback_module_name or f"Module {index + 1}"
        kps: list[KnowledgePoint] = []
        for raw_kp in raw_kps:
            kp_name = _display_name(raw_kp, _KP_NAME_KEYS)
            if len(kp_name) < 2:
                continue
            kp_type = "concept"
            prerequisite_refs: list[str] = []
            topic_source_refs: list[str] = []
            client_ref = ""
            if isinstance(raw_kp, dict):
                kp_type = str(raw_kp.get("type") or "concept").strip().lower()
                if kp_type not in _ALLOWED_KP_TYPES:
                    kp_type = "concept"
                prerequisite_refs = normalize_refs(
                    raw_kp.get("prerequisite_refs"), label="prerequisite"
                )
                topic_source_refs = normalize_refs(
                    raw_kp.get("topic_source_refs"), label="topic source"
                )
                client_ref = str(raw_kp.get("client_ref") or "").strip()
            fields = OutlineFields.parse(raw_kp)
            if not fields.complete:
                return [], {}, f"Knowledge point {kp_name!r}: {fields.error()}."
            objective_problem = PointObjective.problem(kp_name, raw_kp)
            if objective_problem:
                return [], {}, objective_problem
            kps.append(
                KnowledgePoint(
                    id=f"{module_id}_kp{len(kps)}",
                    name=kp_name,
                    type=KnowledgeType(kp_type),
                    module_id=module_id,
                    learning_objective=PointObjective.stored(raw_kp),
                    **fields.values,
                )
            )
            relation_refs[kps[-1].id] = RelationRefs(
                client_ref=client_ref,
                prerequisite_refs=prerequisite_refs,
                topic_source_refs=topic_source_refs,
            )
        if not kps:
            continue
        if len(kps) > _MAX_POINTS_PER_MODULE:
            return (
                [],
                {},
                f"Module {name!r} has {len(kps)} knowledge points; a module holds at most "
                f"{_MAX_POINTS_PER_MODULE}. Split it into two modules.",
            )
        modules.append(
            LearningModule(
                id=module_id,
                name=name,
                order=index,
                objective=raw_objective,
                knowledge_points=kps,
            )
        )
    if not modules:
        return [], {}, _BUILD_SHAPE_ERROR
    return modules, relation_refs, None


def parse_outline(
    sections: Any, path_id: str
) -> tuple[list[LearningModule], dict[str, RelationRefs], str | None]:
    """Read an outline another tool was given: its groups, their relations, and what is wrong."""
    modules, relations, error = _parse_modules_with_refs(sections, path_id, 0)
    if error == _BUILD_SHAPE_ERROR:
        error = (
            "Every group needs knowledge points, and each knowledge point a name of at least "
            "two characters."
        )
    return modules, relations, error


def _parse_modules(
    raw_modules: Any, path_id: str, offset: int, fallback_module_name: str = ""
) -> tuple[list[LearningModule], str | None]:
    modules, _relation_refs, error = _parse_modules_with_refs(
        raw_modules, path_id, offset, fallback_module_name
    )
    return modules, error


__all__ = [
    "_ALLOWED_KP_TYPES",
    "_BUILD_SHAPE_ERROR",
    "_KP_NAME_KEYS",
    "_MAX_POINTS_PER_MODULE",
    "_display_name",
    "_parse_modules",
    "_parse_modules_with_refs",
    "_normalized_module_tree",
    "_humanized",
    "_module_objective",
    "_raw_knowledge_points",
    "parse_outline",
]
