"""A deployment can say which models accept pictures in a file of its own."""

from __future__ import annotations

import json

import pytest

from plugin.tm.infra.registry import model_has_vision
from service.tm_service.app import create_app
from service.tm_service.config import DEFAULT_RUNTIME_DIR, ServiceConfig

ENV = {"TM_SERVICE_TOKEN": "synthetic-start-token", "GOMODEL_API_KEY": "synthetic-model-key"}


def test_the_configured_file_decides(tmp_path) -> None:
    path = tmp_path / "capabilities.json"
    path.write_text(json.dumps({"some-provider/m": {"vision": True}, "blind": {"vision": False}}), encoding="utf-8")
    config = ServiceConfig.from_env({**ENV, "TM_MODEL_CAPABILITIES_PATH": str(path)})
    assert config.model_capabilities_path == path
    assert model_has_vision(str(config.model_capabilities_path), "some-provider/m")
    assert not model_has_vision(str(config.model_capabilities_path), "blind")
    assert not model_has_vision(str(config.model_capabilities_path), "gpt-6-astra")  # only in the bundled file


def test_the_bundled_file_is_the_default() -> None:
    assert ServiceConfig.from_env(ENV).model_capabilities_path == DEFAULT_RUNTIME_DIR / "model_capabilities.json"
    assert model_has_vision("", "gpt-6-astra")


def test_a_missing_file_stops_the_start(tmp_path) -> None:
    missing = tmp_path / "absent.json"
    with pytest.raises(RuntimeError, match="TM_MODEL_CAPABILITIES_PATH is not a file"):
        create_app(ServiceConfig.from_env({**ENV, "TM_MODEL_CAPABILITIES_PATH": str(missing)}))


@pytest.mark.parametrize("contents", ["{bad", "[]"])
def test_a_malformed_capabilities_file_names_the_file_and_stops_the_start(
        tmp_path, contents) -> None:
    capabilities = tmp_path / "capabilities.json"
    capabilities.write_text(contents, encoding="utf-8")
    with pytest.raises(RuntimeError, match=rf"{capabilities}.*JSON"):
        create_app(ServiceConfig.from_env({**ENV, "TM_MODEL_CAPABILITIES_PATH": str(capabilities)}))
