"""Environment-only configuration for tm-service.

Configuration is parsed only from an environment mapping.  The bearer token and
an in-memory snapshot of the configured provider secrets are kept for runtime
authentication/redaction; they are excluded from ``repr`` and are never written
to disk by the service.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import logging
import os
from pathlib import Path
from typing import Any, Mapping, Optional

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_RUNTIME_DIR = REPO_ROOT / "plugin" / "runtime"
DEFAULT_VALVES_PATH = Path(__file__).with_name("valves.json")
#: Valve keys that no longer do anything; a deployed valves file may still carry them.
RETIRED_VALVES = (
    "explanation_mode", "request_forming_model", "planner_timeout_seconds", "planner_skeleton_effort",
    "arc_tools_soft_checks", "steps_tools_repair_rounds", "enable_aux_models", "budget_guard",
    "budget_regens", "enable_l4_review", "writer_stream", "writer_stream_retries",
    "writer_rate_window_seconds", "writer_min_text_rate", "writer_figure_inventory", "writer_raw_dump",
    "max_tokens_writer", "temperature_writer", "enable_figure_route", "enable_figure_trigger",
    "planner_figure_candidates", "planner_figure_candidates_per_step",
    "planner_figure_candidates_timeout_seconds", "planner_figure_images", "writer_figure_images",
    "writer_figure_jev_place", "prewrite_figure_budget_seconds", "step_figure_budget_seconds",
)

log = logging.getLogger("tm_service")


def _path(env: Mapping[str, str], name: str, default: Path) -> Path:
    return Path(env.get(name) or default).expanduser().resolve()


@dataclass(frozen=True)
class ServiceConfig:
    token: str = field(repr=False)
    runtime_dir: Path
    valves_path: Path
    model_registry_path: Path
    model_base_url: str
    model_api_key_env: str
    jev_url: str
    jev_api_key_env: str
    jev_model: str
    model_capabilities_path: Path = DEFAULT_RUNTIME_DIR / "model_capabilities.json"
    retrieval_token: str = field(default="", repr=False)
    host: str = "127.0.0.1"
    port: int = 8000
    # Environment snapshot used for redaction.  Kept out of repr/equality and
    # never persisted.  Supplying this explicitly makes redaction independent
    # of whichever process environment happens to exist at log time.
    secret_environ: Mapping[str, str] = field(
        default_factory=dict, repr=False, compare=False
    )

    @classmethod
    def from_env(cls, environ: Optional[Mapping[str, str]] = None) -> "ServiceConfig":
        env = os.environ if environ is None else environ
        token = str(env.get("TM_SERVICE_TOKEN") or "")
        if not token.strip():
            raise RuntimeError("TM_SERVICE_TOKEN is required; tm-service refuses to start")
        model_api_key_env = str(env.get("TM_MODEL_API_KEY_ENV") or "GOMODEL_API_KEY")
        jev_api_key_env = str(env.get("TM_JEV_API_KEY_ENV") or "OPENROUTER_API_KEY")
        runtime_dir = _path(env, "TM_RUNTIME_DIR", DEFAULT_RUNTIME_DIR)
        return cls(
            token=token,
            retrieval_token=str(env.get("TM_RETRIEVAL_TOKEN") or ""),
            runtime_dir=runtime_dir,
            valves_path=_path(env, "TM_VALVES_PATH", DEFAULT_VALVES_PATH),
            model_registry_path=_path(
                env, "TM_MODEL_REGISTRY_PATH", runtime_dir / "model_registry.json"
            ),
            model_capabilities_path=_path(
                env, "TM_MODEL_CAPABILITIES_PATH", runtime_dir / "model_capabilities.json"
            ),
            model_base_url=str(
                env.get("TM_MODEL_BASE_URL")
                or "http://127.0.0.1:8080/v1"
            ).rstrip("/"),
            model_api_key_env=model_api_key_env,
            jev_url=str(
                env.get("TM_JEV_URL")
                or "http://127.0.0.1:8000/decisions"
            ),
            jev_api_key_env=jev_api_key_env,
            jev_model=str(env.get("TM_JEV_MODEL") or ""),
            host=str(env.get("TM_HOST") or "127.0.0.1"),
            port=int(env.get("TM_PORT") or "8000"),
            secret_environ={
                name: str(env.get(name) or "")
                for name in (model_api_key_env, jev_api_key_env)
            },
        )

    def validate(self) -> None:
        if not str(self.token or "").strip():
            raise RuntimeError(
                "TM_SERVICE_TOKEN is required; tm-service refuses to start"
            )
        if not self.valves_path.is_file():
            raise RuntimeError(f"TM_VALVES_PATH is not a file: {self.valves_path}")
        if not self.model_registry_path.is_file():
            raise RuntimeError(
                f"TM_MODEL_REGISTRY_PATH is not a file: {self.model_registry_path}"
            )
        # Without the file every model would silently count as unable to see pictures.
        if not self.model_capabilities_path.is_file():
            raise RuntimeError(
                f"TM_MODEL_CAPABILITIES_PATH is not a file: {self.model_capabilities_path}"
            )
        from tm.infra.registry import load_model_capabilities
        load_model_capabilities(str(self.model_capabilities_path))
        valves = self.load_valves()
        for key in RETIRED_VALVES:
            if key in valves:
                log.warning("retired_valve_ignored key=%s", key)
        self._check_models_registered(valves)

    def _check_models_registered(self, valves: Mapping[str, Any]) -> None:
        """Refuse to start when a setting names a model the registry does not have.

        Every turn that needs the model would fail, a wrong writer only after the plan was paid for.
        """
        # app installs the plugin import path after importing this config module.
        from tm.infra.registry import ModelRegistry
        from tm.services.configured_models import unregistered_models

        registry = ModelRegistry(json.loads(self.build_registry_json()))
        missing = unregistered_models(registry, valves)
        if missing:
            settings = "; ".join(f"{setting}={model!r}" for setting, model in missing.items())
            raise RuntimeError(
                f"tm-service refuses to start: not registered in the model registry "
                f"{self.model_registry_path}: {settings} (valves file: {self.valves_path})"
            )

    def load_valves(self) -> dict[str, Any]:
        try:
            raw = json.loads(self.valves_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise RuntimeError(
                f"valves file {self.valves_path} could not be read as JSON: {exc}"
            ) from exc
        if not isinstance(raw, dict):
            raise RuntimeError(
                f"valves file {self.valves_path} must be a JSON object, got "
                f"{type(raw).__name__}"
            )
        return raw


    def build_registry_json(self) -> str:
        # app installs the plugin import path after importing this config module.
        from tm.infra.registry import default_jev_model

        try:
            raw = json.loads(self.model_registry_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise RuntimeError(
                f"model registry file {self.model_registry_path} could not be read as JSON: {exc}"
            ) from exc
        if not isinstance(raw, dict):
            raise RuntimeError(
                f"model registry file {self.model_registry_path} must be a JSON object, got "
                f"{type(raw).__name__}"
            )
        providers = raw.setdefault("providers", {})
        model_provider = providers.setdefault("gomodel", {})
        model_provider["base_url"] = self.model_base_url
        model_provider["api_key_env"] = self.model_api_key_env
        systemone = raw.setdefault("systemone", {})
        judges = systemone.setdefault("providers", {})
        jev = judges.setdefault("jev", {})
        jev["endpoint"] = self.jev_url
        jev["api_key_env"] = self.jev_api_key_env
        jev["model"] = self.jev_model or jev.get("model") or default_jev_model()
        return json.dumps(raw, ensure_ascii=False)

    def secret_values(self) -> tuple[str, ...]:
        """Resolve secret values only for redaction, never for persistence/logging.

        A config built by ``from_env(environ=...)`` carries that mapping so the
        redactor sees the injected values rather than relying on the ambient
        ``os.environ``.  Directly-constructed configs still fall back to
        ``os.environ`` for backward compatibility with embedded callers.
        """
        names = (self.model_api_key_env, self.jev_api_key_env)
        values = [self.token, self.retrieval_token]
        for name in names:
            value = self.secret_environ.get(name, "") if self.secret_environ else ""
            if not value:
                value = os.environ.get(name, "")
            values.append(value)
        return tuple(v for v in values if v)
