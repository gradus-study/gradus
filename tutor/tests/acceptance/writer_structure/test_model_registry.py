"""Vision support is declared in ``model_capabilities.json``, not in the model registry."""

from .conftest import RUNTIME


def test_model_registry_gets_no_vision_flag():
    assert "vision" not in (RUNTIME / "model_registry.json").read_text(encoding="utf-8")
