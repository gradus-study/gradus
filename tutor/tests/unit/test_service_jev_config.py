"""JEV defaults come from the registry; environment overrides stay explicit."""

import json

import pytest

from service.tm_service.config import ServiceConfig


@pytest.mark.parametrize("registry_model", [None, "", "registry/test-model"])
@pytest.mark.parametrize("env_model", [None, "", "env/test-model"])
def test_service_jev_model_precedence(tmp_path, registry_model, env_model):
    jev = {} if registry_model is None else {"model": registry_model}
    path = tmp_path / "model_registry.json"
    path.write_text(json.dumps({"systemone": {"providers": {"jev": jev}}}))
    env = {
        "TM_SERVICE_TOKEN": "test-token",
        "TM_MODEL_REGISTRY_PATH": str(path),
    }
    if env_model is not None:
        env["TM_JEV_MODEL"] = env_model
    config = ServiceConfig.from_env(env)
    registry = json.loads(config.build_registry_json())
    assert registry["systemone"]["providers"]["jev"]["model"] == (
        env_model or registry_model or "typesafe/jev-1.16"
    )


def test_service_bundled_default():
    config = ServiceConfig.from_env({"TM_SERVICE_TOKEN": "test-token"})
    registry = json.loads(config.build_registry_json())
    assert registry["systemone"]["providers"]["jev"]["model"] == "typesafe/jev-1.16"
