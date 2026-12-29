"""The service refuses to start on settings that name a model the registry does not have."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from service.tm_service.app import create_app
from service.tm_service.config import DEFAULT_RUNTIME_DIR, ServiceConfig

REGISTERED = "deepseek-flash"


def _start(tmp_path: Path, valves: dict[str, Any], registry: dict[str, Any] | None = None) -> None:
    """Start with these valves and a registry file kept outside the runtime directory, as in production."""
    raw = json.loads((DEFAULT_RUNTIME_DIR / "model_registry.json").read_text(encoding="utf-8"))
    (tmp_path / "registry.json").write_text(json.dumps({**raw, **(registry or {})}), encoding="utf-8")
    (tmp_path / "valves.json").write_text(json.dumps(valves), encoding="utf-8")
    create_app(ServiceConfig.from_env({
        "TM_SERVICE_TOKEN": "synthetic-start-token", "GOMODEL_API_KEY": "synthetic-model-key",
        "TM_VALVES_PATH": str(tmp_path / "valves.json"),
        "TM_MODEL_REGISTRY_PATH": str(tmp_path / "registry.json")}))


def _experiment(**arm: Any) -> dict[str, Any]:
    return {"dialogue_experiment": {"salt": "s", "accounts": ["private-account"],
                                    "arms": {"base": {}, "other": arm}}}


@pytest.mark.parametrize("valves, registry, setting", [
    ({"planner_model": "gone"}, {}, "planner_model='gone'"),
    ({"writer_model": "gone"}, {}, "writer_model='gone'"),
    (_experiment(planner_model="gone"), {}, "dialogue_experiment.arms.other.planner_model='gone'"),
    (_experiment(writer_model="gone"), {}, "dialogue_experiment.arms.other.writer_model='gone'"),
    ({}, {"default_planner": "gone"}, "default_planner='gone'"),
    ({}, {"default_writer": "gone"}, "default_writer='gone'"),
    ({}, {"default_writer": ""}, "default_writer=''"),
    ({}, {"tiers": {"planner": {"default": "gone"}}}, "tiers.planner.default='gone'"),
    ({}, {"tiers": {"writer": {"cs": {"standard": "gone"}}}}, "tiers.writer.cs.standard='gone'"),
    ({}, {"tiers": {"writer": {"default": {"standard": REGISTERED, "complex": "gone"}}}},
     "tiers.writer.default.complex='gone'"),
    ({}, {"tiers": {"planner": {"standard": "gone"}}}, "tiers.planner.standard='gone'"),
    ({"writer_model": "homeless"}, {"models": [
        {"id": REGISTERED, "provider": "gomodel", "model": "m"},
        {"id": "homeless", "provider": "no-such-provider", "model": "m"}],
        "default_planner": REGISTERED, "default_writer": REGISTERED, "tiers": {}}, "writer_model='homeless'"),
])
def test_an_unregistered_model_stops_the_start(tmp_path, valves, registry, setting) -> None:
    with pytest.raises(RuntimeError) as caught:
        _start(tmp_path, valves, registry)
    message = str(caught.value)
    assert f": {setting} (valves file: " in message  # the one setting at fault, and no other
    assert str(tmp_path / "registry.json") in message and str(tmp_path / "valves.json") in message
    for private in ("synthetic-start-token", "synthetic-model-key", "private-account"):
        assert private not in message


@pytest.mark.parametrize("broken, contents, error, message", [
    ("valves.json", None, RuntimeError, "TM_VALVES_PATH is not a file"),
    ("valves.json", "", RuntimeError, "valves.json.*could not be read as JSON.*Expecting value"),
    ("valves.json", "{bad", RuntimeError, "valves.json.*could not be read as JSON.*Expecting property name"),
    ("valves.json", "[]", RuntimeError, "valves.json.*must be a JSON object"),
    ("registry.json", None, RuntimeError, "TM_MODEL_REGISTRY_PATH is not a file"),
    ("registry.json", "", RuntimeError, "registry.json.*could not be read as JSON.*Expecting value"),
    ("registry.json", "{bad", RuntimeError, "registry.json.*could not be read as JSON.*Expecting property name"),
])
def test_a_missing_or_unreadable_settings_file_stops_the_start(
        tmp_path, broken, contents, error, message) -> None:
    registry = (DEFAULT_RUNTIME_DIR / "model_registry.json").read_text(encoding="utf-8")
    (tmp_path / "registry.json").write_text(registry, encoding="utf-8")
    (tmp_path / "valves.json").write_text("{}", encoding="utf-8")
    config = ServiceConfig.from_env({
        "TM_SERVICE_TOKEN": "synthetic-start-token", "GOMODEL_API_KEY": "synthetic-model-key",
        "TM_VALVES_PATH": str(tmp_path / "valves.json"),
        "TM_MODEL_REGISTRY_PATH": str(tmp_path / "registry.json")})
    create_app(config)
    if contents is None:
        (tmp_path / broken).unlink()
    else:
        (tmp_path / broken).write_text(contents, encoding="utf-8")

    with pytest.raises(error, match=message):
        create_app(config)


@pytest.mark.parametrize(("broken", "contents", "expected"), [
    ("valves.json", "[]", "valves.json.*JSON object"),
    ("registry.json", "[]", "registry.json.*JSON object"),
])
def test_a_wrong_type_settings_file_names_the_file_and_explains_the_type(
        tmp_path, broken, contents, expected) -> None:
    registry = (DEFAULT_RUNTIME_DIR / "model_registry.json").read_text(encoding="utf-8")
    (tmp_path / "registry.json").write_text(registry, encoding="utf-8")
    (tmp_path / "valves.json").write_text("{}", encoding="utf-8")
    config = ServiceConfig.from_env({
        "TM_SERVICE_TOKEN": "synthetic-start-token", "GOMODEL_API_KEY": "synthetic-model-key",
        "TM_VALVES_PATH": str(tmp_path / "valves.json"),
        "TM_MODEL_REGISTRY_PATH": str(tmp_path / "registry.json")})
    (tmp_path / broken).write_text(contents, encoding="utf-8")

    with pytest.raises(RuntimeError, match=expected):
        create_app(config)


def test_every_wrong_setting_is_named_at_once(tmp_path) -> None:
    with pytest.raises(RuntimeError) as caught:
        _start(tmp_path, {"planner_model": "gone-1", "writer_model": "gone-2", "planner_second_model": "gone-3"})
    assert "planner_model='gone-1'; writer_model='gone-2'; planner_second_model='gone-3'" in str(caught.value)


@pytest.mark.parametrize("valves, registry", [
    ({}, {}),
    ({"planner_model": REGISTERED, "writer_model": REGISTERED, "planner_second_model": REGISTERED,
      **_experiment(planner_model=REGISTERED, writer_model=REGISTERED)}, {}),
    # The gateway-side name addresses the entry too.
    ({"planner_model": "some-provider/m"}, {"models": [
        {"id": REGISTERED, "provider": "gomodel", "model": "some-provider/m"}],
        "default_planner": REGISTERED, "default_writer": REGISTERED, "tiers": {}}),
    # Entries no turn reads: tiers behind a valve, and the planner's tiers per discipline.
    ({"writer_model": REGISTERED}, {"tiers": {"writer": {"default": "gone"}, "planner": {"math": "gone"}}}),
])
def test_settings_every_turn_can_use_start(tmp_path, valves, registry) -> None:
    _start(tmp_path, valves, registry)


@pytest.mark.parametrize("valves, field", [
    ({"some_forgotten_key": "private-value"}, "some_forgotten_key"),
    ({"explanation_mode": "private-value"}, "explanation_mode"),
    ({"dialogue_experiment": {"arms": {"a": {"planner_model": "private-value"}}}},
     "dialogue_experiment"),
    (_experiment(mode="private-value"), "arms.other.mode"),
    (_experiment(claim_check="private-value"), "arms.other.claim_check"),
    ({"dialogue_experiment": "{private-value"}, "json_invalid"),
])
def test_invalid_valves_stop_startup_without_echoing_values(tmp_path, valves, field) -> None:
    with pytest.raises(RuntimeError, match=field) as error:
        _start(tmp_path, valves)
    assert "private-value" not in str(error.value)
    assert "private-account" not in str(error.value)
