# Modified by the Gradus project, 2026.
"""Public request contracts and config validators for built-in capabilities."""

from __future__ import annotations

from collections.abc import Mapping
from importlib import import_module
from typing import Any

from pydantic import BaseModel, ValidationError

from deeptutor.modules.catalog import contribution_enabled, manifests
from deeptutor.runtime.capability_catalog import EmptyConfig


class ChatRequestConfig(EmptyConfig):
    pass


class MasteryPathRequestConfig(EmptyConfig):
    pass




def _clean_public_config(raw_config: dict[str, Any] | None) -> dict[str, Any]:
    if raw_config is None:
        return {}
    if not isinstance(raw_config, dict):
        raise ValueError("Capability config must be an object.")
    return dict(raw_config)


def _validate_model(
    model_type: type[BaseModel],
    raw_config: dict[str, Any] | None,
    *,
    label: str,
) -> BaseModel:
    cleaned = _clean_public_config(raw_config)
    try:
        return model_type.model_validate(cleaned)
    except ValidationError as exc:
        details = "; ".join(
            f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
            for error in exc.errors()
        )
        raise ValueError(f"Invalid {label} config: {details}") from exc


def validate_chat_request_config(raw_config: dict[str, Any] | None) -> ChatRequestConfig:
    return _validate_model(ChatRequestConfig, raw_config, label="chat")


def build_request_schema(model_type: type[BaseModel]) -> dict[str, Any]:
    return model_type.model_json_schema(mode="validation")


class _Contracts(Mapping):
    def __init__(self, kind: str):
        self.kind = kind

    def __iter__(self):
        return iter(
            name
            for module in manifests().values()
            for name in module["capabilities"]
            if contribution_enabled("capabilities", name)
        )

    def __len__(self):
        return sum(1 for _ in self)

    def __getitem__(self, name):
        if not contribution_enabled("capabilities", name):
            raise KeyError(name)
        spec = next(
            (
                module["capabilities"][name]
                for module in manifests().values()
                if name in module["capabilities"]
            ),
            None,
        )
        if spec is None:
            raise KeyError(name)
        module, attribute = spec["config_model"].split(":")
        model = getattr(import_module(module), attribute)
        if self.kind == "models":
            return model
        if self.kind == "schemas":
            return build_request_schema(model)
        if "validator" in spec:
            reference, attribute = spec["validator"].split(":")
            return getattr(import_module(reference), attribute)
        return lambda raw: _validate_model(model, raw, label=name.replace("_", " "))


CAPABILITY_CONFIG_MODELS = _Contracts("models")
CAPABILITY_CONFIG_VALIDATORS = _Contracts("validators")
CAPABILITY_REQUEST_SCHEMAS = _Contracts("schemas")


def __getattr__(name: str):
    # Preserve imports used by SDK clients while leaving absent modules cold.
    for module in manifests().values():
        for spec in module["capabilities"].values():
            reference, attribute = spec["config_model"].split(":")
            if attribute == name and reference != __name__:
                return getattr(import_module(reference), attribute)
    raise AttributeError(name)


def validate_capability_config(
    capability: str, raw_config: dict[str, Any] | None
) -> dict[str, Any]:
    validator = CAPABILITY_CONFIG_VALIDATORS.get(capability)
    if validator is None:
        return _clean_public_config(raw_config)
    model = validator(raw_config)
    if isinstance(model, BaseModel):
        return model.model_dump(exclude_none=True)
    return _clean_public_config(raw_config)


def get_capability_request_schema(capability: str) -> dict[str, Any]:
    return dict(CAPABILITY_REQUEST_SCHEMAS.get(capability, {}))


__all__ = [
    "CAPABILITY_CONFIG_VALIDATORS",
    "CAPABILITY_CONFIG_MODELS",
    "CAPABILITY_REQUEST_SCHEMAS",
    "ChatRequestConfig",
    "MasteryPathRequestConfig",
    "build_request_schema",
    "get_capability_request_schema",
    "validate_capability_config",
    "validate_chat_request_config",
]
