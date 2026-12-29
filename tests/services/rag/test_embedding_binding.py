# Modified by the Gradus project, 2026.
from __future__ import annotations

import json
from pathlib import Path

import pytest

from deeptutor.services.embedding.config import get_embedding_config
from deeptutor.services.rag import embedding_binding as binding


class StoredCatalog:
    """The model catalog file the server reads, edited the way the settings page saves it."""

    def __init__(self, path: Path):
        self.path = path
        self.save(
            {
                "version": 1,
                "services": {
                    "embedding": {
                        "active_profile_id": "p",
                        "active_model_id": "a",
                        "profiles": [
                            {
                                "id": "p",
                                "name": "Provider",
                                "binding": "custom",
                                "api_key": "original-key",
                                "base_url": "https://example.test/v1/embeddings",
                                "models": [
                                    {"id": "a", "model": "embed-a", "dimension": "2"},
                                    {"id": "b", "model": "embed-b", "dimension": "3"},
                                ],
                            }
                        ],
                    }
                },
            }
        )

    def save(self, value: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(value), encoding="utf-8")

    def edit(self, change) -> None:
        value = json.loads(self.path.read_text(encoding="utf-8"))
        change(value["services"]["embedding"])
        self.save(value)


@pytest.fixture
def catalog(mu_isolated_root, monkeypatch) -> StoredCatalog:
    from deeptutor.services.config.model_catalog import ModelCatalogService
    from deeptutor.services.path_service import get_path_service

    monkeypatch.setattr(ModelCatalogService, "_instances", {})
    return StoredCatalog(get_path_service().get_settings_file("model_catalog"))


def selection(model="a"):
    return {"profile_id": "p", "model_id": model}


def write_entry(root, name="kb", model="a", **overrides):
    config = get_embedding_config(selection(model))
    entry = {
        "path": name,
        "rag_provider": "library_search",
        "status": "ready",
        **binding.binding_fields(selection(model), config),
        **overrides,
    }
    path = root / "kb_config.json"
    payload = json.loads(path.read_text()) if path.exists() else {"knowledge_bases": {}}
    payload["knowledge_bases"][name] = entry
    path.write_text(json.dumps(payload))
    (root / name / "raw").mkdir(parents=True, exist_ok=True)
    return entry


def read_entry(root, name="kb"):
    return json.loads((root / "kb_config.json").read_text())["knowledge_bases"][name]


def test_default_change_and_key_rotation_do_not_invalidate_binding(catalog, tmp_path):
    entry = write_entry(tmp_path)

    def rotate(embedding):
        embedding["active_model_id"] = "b"
        embedding["profiles"][0]["api_key"] = "rotated-key"

    catalog.edit(rotate)
    state, config = binding.binding_status(entry)
    assert state == "ready"
    assert config.model == "embed-a"
    assert config.api_key == "rotated-key"
    assert "original-key" not in json.dumps(entry)


def test_deleted_or_edited_model_does_not_fall_back(catalog, tmp_path):
    entry = write_entry(tmp_path)
    catalog.edit(
        lambda embedding: embedding["profiles"][0]["models"][0].update(model="other-space")
    )
    assert binding.binding_status(entry)[0] == "changed"
    catalog.edit(lambda embedding: embedding["profiles"][0]["models"].pop(0))
    assert binding.binding_status(entry)[0] == "missing"
    with pytest.raises(ValueError, match="deleted"):
        get_embedding_config(selection())


@pytest.mark.asyncio
async def test_old_full_config_updates_preserve_binding(catalog, tmp_path, monkeypatch):
    from fastapi import HTTPException

    from deeptutor.api.routers import knowledge
    from deeptutor.knowledge.manager import KnowledgeBaseManager
    from deeptutor.services.config.knowledge_base_config import KnowledgeBaseConfigService

    write_entry(tmp_path)
    service = KnowledgeBaseConfigService(tmp_path / "kb_config.json")
    monkeypatch.setattr(knowledge, "kb_manager", KnowledgeBaseManager(str(tmp_path)))
    payload = {**service.get_kb_config("kb"), "search_mode": "local"}
    assert (await knowledge.update_kb_config("kb", payload))["status"] == "success"
    assert read_entry(tmp_path)["embedding_selection"] == selection("a")
    with pytest.raises(HTTPException) as exc:
        await knowledge.update_kb_config("kb", {**payload, "embedding_selection": selection("b")})
    assert exc.value.status_code == 409
