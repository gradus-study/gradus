# Modified by the Gradus project, 2026.
"""Connections: one credential typed once, mirrored into linked profiles."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from deeptutor.services.config.model_catalog import (
    CATALOG_SECRET_MASK,
    ModelCatalogService,
    redact_catalog_secrets,
    restore_catalog_secrets,
)


def _linked_catalog(service: ModelCatalogService, **overrides: Any) -> dict[str, Any]:
    catalog = service.load()
    catalog["connections"] = [
        {
            "id": "conn-1",
            "name": "Custom",
            "provider": "custom",
            "api_key": "test-secret",
            "base_url": "http://127.0.0.1:8765/v1",
            **overrides,
        }
    ]
    for service_name, model in (("llm", "test-chat"), ("embedding", "test-embedding")):
        catalog["services"][service_name]["profiles"] = [
            {
                "id": f"{service_name}-1",
                "name": "Custom",
                "binding": "custom",
                "connection_id": "conn-1",
                "base_url": "",
                "api_key": "",
                "models": [{"id": f"{service_name}-model", "model": model}],
            }
        ]
    return catalog


def test_save_mirrors_credentials_and_embedding_endpoint(tmp_path: Path) -> None:
    service = ModelCatalogService(path=tmp_path / "model_catalog.json")
    saved = service.save(_linked_catalog(service))

    llm = saved["services"]["llm"]["profiles"][0]
    embedding = saved["services"]["embedding"]["profiles"][0]
    assert llm["api_key"] == "test-secret"
    assert llm["base_url"] == "http://127.0.0.1:8765/v1"
    assert embedding["api_key"] == "test-secret"
    assert embedding["base_url"] == "http://127.0.0.1:8765/v1/embeddings"


def test_blank_connection_base_preserves_profile_endpoint(tmp_path: Path) -> None:
    service = ModelCatalogService(path=tmp_path / "model_catalog.json")
    catalog = _linked_catalog(service, base_url="")
    catalog["services"]["embedding"]["profiles"][0]["base_url"] = (
        "http://127.0.0.1:9000/custom-embeddings"
    )

    saved = service.save(catalog)

    assert saved["services"]["embedding"]["profiles"][0]["base_url"] == (
        "http://127.0.0.1:9000/custom-embeddings"
    )


def test_rotating_connection_key_reaches_linked_profiles(tmp_path: Path) -> None:
    service = ModelCatalogService(path=tmp_path / "model_catalog.json")
    service.save(_linked_catalog(service))
    rotated = service.update(
        lambda catalog: catalog["connections"][0].update({"api_key": "rotated-secret"})
    )

    assert rotated["services"]["llm"]["profiles"][0]["api_key"] == "rotated-secret"
    assert rotated["services"]["embedding"]["profiles"][0]["api_key"] == "rotated-secret"


def test_deleting_connection_unlinks_without_wiping_credentials(tmp_path: Path) -> None:
    service = ModelCatalogService(path=tmp_path / "model_catalog.json")
    service.save(_linked_catalog(service))
    remaining = service.update(lambda catalog: catalog.update({"connections": []}))

    profile = remaining["services"]["llm"]["profiles"][0]
    assert "connection_id" not in profile
    assert profile["api_key"] == "test-secret"


def test_connection_secrets_survive_redact_edit_restore(tmp_path: Path) -> None:
    service = ModelCatalogService(path=tmp_path / "model_catalog.json")
    current = service.save(_linked_catalog(service))
    redacted = redact_catalog_secrets(current)
    assert redacted["connections"][0]["api_key"] == CATALOG_SECRET_MASK
    redacted["connections"][0]["name"] = "Renamed"
    restored = restore_catalog_secrets(redacted, current)
    assert restored["connections"][0]["api_key"] == "test-secret"
    assert restored["connections"][0]["name"] == "Renamed"
