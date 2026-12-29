# Modified by the Gradus project, 2026.
"""Regression: catalog profiles remain authoritative over legacy environment values."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from deeptutor.services.config.model_catalog import ModelCatalogService


def _catalog_with_profiles() -> dict[str, Any]:
    return {
        "services": {
            "llm": {
                "active_profile_id": "llm-p",
                "active_model_id": "llm-m",
                "profiles": [
                    {
                        "id": "llm-p",
                        "name": "Custom",
                        "binding": "custom",
                        "base_url": "http://127.0.0.1:8765/v1",
                        "api_key": "llm-key",
                        "models": [{"id": "llm-m", "model": "test-chat"}],
                    }
                ],
            },
            "embedding": {
                "active_profile_id": "emb-p2",
                "active_model_id": "emb-m2",
                "profiles": [
                    {
                        "id": "emb-p1",
                        "name": "Default embeddings",
                        "binding": "custom",
                        "base_url": "http://127.0.0.1:8765/v1/embeddings",
                        "api_key": "default-key",
                        "models": [{"id": "emb-m1", "model": "test-embedding"}],
                    },
                    {
                        "id": "emb-p2",
                        "name": "Second custom endpoint",
                        "binding": "custom",
                        "base_url": "https://embedding.example/v2/encode",
                        "api_key": "second-key",
                        "models": [{"id": "emb-m2", "model": "other-embedding"}],
                    },
                ],
            },
            "search": {"active_profile_id": None, "profiles": []},
        }
    }


def test_user_added_second_profile_survives_reload(tmp_path: Path) -> None:
    path = tmp_path / "model_catalog.json"
    path.write_text(json.dumps(_catalog_with_profiles()), encoding="utf-8")

    loaded = ModelCatalogService(path).load()

    embeddings = loaded["services"]["embedding"]["profiles"]
    second = next(profile for profile in embeddings if profile["id"] == "emb-p2")
    assert second["base_url"] == "https://embedding.example/v2/encode"
    assert second["api_key"] == "second-key"
    assert second["binding"] == "custom"
    assert len(embeddings) == 2


def test_existing_custom_catalog_remains_source_of_truth(tmp_path: Path) -> None:
    path = tmp_path / "model_catalog.json"
    catalog = _catalog_with_profiles()
    catalog["services"]["embedding"]["profiles"] = [catalog["services"]["embedding"]["profiles"][0]]
    catalog["services"]["embedding"]["active_profile_id"] = "emb-p1"
    catalog["services"]["embedding"]["active_model_id"] = "emb-m1"
    catalog["services"]["embedding"]["profiles"][0]["base_url"] = "https://custom.example/exact"
    path.write_text(json.dumps(catalog), encoding="utf-8")

    loaded = ModelCatalogService(path).load()

    profile = loaded["services"]["embedding"]["profiles"][0]
    assert profile["base_url"] == "https://custom.example/exact"
    assert profile["api_key"] == "default-key"
    assert profile["models"][0]["model"] == "test-embedding"
