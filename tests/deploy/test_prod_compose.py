"""Production configuration guards for the Gradus stack."""

from __future__ import annotations

from pathlib import Path

import yaml

PROD = Path(__file__).resolve().parents[2] / "deploy" / "prod"


def test_retired_progress_configuration_is_absent() -> None:
    services = yaml.safe_load((PROD / "compose.yaml").read_text(encoding="utf-8"))["services"]
    for service in services.values():
        assert not any(name.startswith("TM_STATE") for name in service.get("environment", {}))
    for path in (PROD / ".env.example", PROD.parents[1] / "docs" / "deployment.md"):
        assert "TM_STATE" not in path.read_text(encoding="utf-8")


def test_app_receives_application_session_configuration() -> None:
    """Login denies without the signing key, so compose must pass it to the app."""
    services = yaml.safe_load((PROD / "compose.yaml").read_text(encoding="utf-8"))["services"]
    environment = services["app"]["environment"]
    assert environment["GRADUS_SESSION_SIGNING_KEY"].startswith("${GRADUS_SESSION_SIGNING_KEY:?")
    assert "GRADUS_SESSION_TTL_SECONDS" not in environment
    assert environment["GRADUS_BROWSER_ORIGINS"].startswith("${GRADUS_BROWSER_ORIGINS:?")


def test_model_gateway_key_is_isolated_from_the_app() -> None:
    services = yaml.safe_load((PROD / "compose.yaml").read_text(encoding="utf-8"))["services"]
    assert "GOMODEL_API_KEY" not in services["app"]["environment"]
    tutor = services["tm-service"]["environment"]
    assert tutor["GOMODEL_API_KEY"] == "${GOMODEL_API_KEY:-}"
    assert tutor["TM_MODEL_API_KEY_ENV"] == "${TM_MODEL_API_KEY_ENV:-GOMODEL_API_KEY}"


def test_tutor_runs_from_the_app_image_without_app_data_or_keys() -> None:
    """One image holds both programs, so only compose keeps the tutor away from student data."""
    services = yaml.safe_load((PROD / "compose.yaml").read_text(encoding="utf-8"))["services"]
    app, tutor = services["app"], services["tm-service"]
    assert tutor["image"] == app["image"]
    # The image's entrypoint would prepare the data directory and start the backend.
    assert tutor["entrypoint"] == ["/app/tutor/service/start.sh"]
    assert (PROD.parents[1] / "tutor/service/start.sh").stat().st_mode & 0o111
    assert tutor["user"] == "1000:1000"
    assert "/healthz" in tutor["healthcheck"]["test"][-1]

    mounts = {volume.rsplit("}", 1)[1] for volume in tutor["volumes"]}
    assert mounts == {"/tm-logs:/app/tutor/plugin/runtime/logs", ":/app/config:ro"}
    keys = {name for name in tutor["environment"] if name.endswith(("_KEY", "_TOKEN", "_SECRET"))}
    assert keys == {
        "TM_SERVICE_TOKEN",
        "TM_RETRIEVAL_TOKEN",
        "GOMODEL_API_KEY",
        "OPENROUTER_API_KEY",
    }
