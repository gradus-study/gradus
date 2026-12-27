# MIT-licensed project file (not derived from DeepTutor sources).
"""Model settings must identify every model a turn may call."""

from __future__ import annotations

from tm.infra.registry import ModelRegistry
from tm.services.configured_models import unregistered_models


def _registry(**extra: object) -> ModelRegistry:
    raw = {
        "providers": {"synthetic": {"base_url": "http://127.0.0.1:9/v1"}},
        "models": [
            {"id": "planner", "provider": "synthetic", "model": "planner-wire"},
            {"id": "writer", "provider": "synthetic", "model": "writer-wire"},
        ],
        "default_planner": "planner",
        "default_writer": "writer",
        "tiers": {},
    }
    raw.update(extra)
    return ModelRegistry(raw)


def test_registered_defaults_and_all_turn_overrides_are_accepted() -> None:
    registry = _registry(
        tiers={
            "planner": {"default": {"standard": "planner"}},
            "writer": {"default": {"standard": "writer"}},
        }
    )
    valves = {
        "planner_model": "planner",
        "writer_model": "writer",
        "planner_second_model": "planner",
        "dialogue_experiment": {
            "salt": "synthetic-salt",
            "accounts": ["synthetic-account"],
            "arms": {"comparison": {"planner_model": "planner", "writer_model": "writer"}},
        },
    }

    assert unregistered_models(registry, valves) == {}


def test_missing_registration_details_and_unknown_names_are_reported() -> None:
    registry = _registry(
        models=[
            {"id": "planner", "provider": "synthetic"},
            {"id": "writer", "provider": "synthetic", "model": "writer-wire"},
        ],
        default_planner="planner",
        default_writer="missing-default",
        tiers={"writer": {"default": {"standard": "missing-tier"}}},
    )

    assert unregistered_models(
        registry,
        {
            "planner_model": "missing-planner",
            "planner_second_model": "missing-second",
            "dialogue_experiment": {
                "salt": "synthetic-salt",
                "accounts": ["synthetic-account"],
                "arms": {"comparison": {"writer_model": "missing-arm"}},
            },
        },
    ) == {
        "default_planner": "planner",
        "default_writer": "missing-default",
        "planner_model": "missing-planner",
        "planner_second_model": "missing-second",
        "tiers.writer.default.standard": "missing-tier",
        "dialogue_experiment.arms.comparison.writer_model": "missing-arm",
    }


def test_settings_that_no_turn_reads_are_not_reported() -> None:
    registry = _registry(
        tiers={
            "planner": {
                "default": {"standard": "planner", "_note": "missing"},
                "mathematics": {"standard": "missing"},
            }
        }
    )

    assert unregistered_models(
        registry, {"dialogue_experiment": {"arms": {"comparison": {"planner_model": "missing"}}}}
    ) == {}


def test_the_planner_tier_a_turn_falls_back_to_is_checked() -> None:
    registry = _registry(tiers={"planner": {"default": {"standard": "missing"}}})

    assert unregistered_models(registry, {}) == {"tiers.planner.default.standard": "missing"}
