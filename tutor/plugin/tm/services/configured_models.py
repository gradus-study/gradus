"""Which models the deployment's settings can send a turn to, and which of them are not registered."""

from __future__ import annotations

from typing import Any, Dict, Mapping

from ..infra.registry import ModelRegistry
from .dialogue_arms import parse_experiment


def unregistered_models(registry: ModelRegistry, valves: Mapping[str, Any]) -> Dict[str, Any]:
    """Settings whose model no turn could call, as ``{setting: model id}``; empty when all are fine.

    Checked: the registry's ``default_planner`` and ``default_writer``, the ``planner_model``,
    ``planner_second_model`` and ``writer_model`` valves, the ``tiers`` picks where such a valve is empty, and every arm of
    ``dialogue_experiment`` (an invalid experiment is off, as it is for a turn). Other valve keys,
    retired ones included, are not read.
    """
    named: Dict[str, Any] = {}
    for role in ("planner", "writer"):
        named[f"default_{role}"] = registry.raw.get(f"default_{role}", "")
        valve = valves.get(f"{role}_model", "")
        if valve != "":
            named[f"{role}_model"] = valve
        else:
            named.update(_tier_picks(registry, role))
    if second := valves.get("planner_second_model"):
        named["planner_second_model"] = second
    experiment = parse_experiment(valves.get("dialogue_experiment"))
    for name, arm in (experiment.arms if experiment is not None else {}).items():
        for key in ("planner_model", "writer_model"):
            if getattr(arm, key):
                named[f"dialogue_experiment.arms.{name}.{key}"] = getattr(arm, key)
    return {setting: model for setting, model in named.items() if not registry.is_registered(model)}


def _tier_picks(registry: ModelRegistry, role: str) -> Dict[str, Any]:
    """The models ``ModelRegistry.pick_by_tier`` can return for ``role``."""
    nodes = (registry.raw.get("tiers") or {}).get(role) or {}
    picks: Dict[str, Any] = {}
    for discipline, node in nodes.items():
        # The planner is picked without a discipline, so its per-discipline entries are never read.
        if discipline.startswith("_") or (role == "planner" and discipline not in ("default", "standard")):
            continue
        for tier, model in (node if isinstance(node, dict) else {"": node}).items():
            if model and not tier.startswith("_"):
                picks[".".join(filter(None, ("tiers", role, discipline, tier)))] = model
    return picks
