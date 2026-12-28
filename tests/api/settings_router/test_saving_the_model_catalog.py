# Modified by the Gradus project, 2026.
"""Saving providers and models: keys stay on the server, and one change leaves the rest alone."""

from __future__ import annotations

from copy import deepcopy
import json
import os

import pytest

from deeptutor.services.llm.client import get_llm_client

pytestmark = pytest.mark.no_account

SPEECH = {
    "active_profile_id": "stt-profile",
    "active_model_id": "stt-model",
    "profiles": [
        {
            "id": "stt-profile",
            "name": "Live STT",
            "binding": "openai",
            "base_url": "https://old-stt.example/v1",
            "api_key": "old-stt-key",
            "models": [{"id": "stt-model", "name": "Whisper", "model": "whisper-1"}],
        }
    ],
}


def _profile(catalog: dict, service: str) -> dict:
    return catalog["services"][service]["profiles"][0]


def _stored(path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_model_menu_shows_models_without_address_or_key(admin, catalog_file, make_catalog):
    catalog = make_catalog("old")
    # This model can see pictures unless the catalog says otherwise, as it does here.
    model = {"id": "llm-model", "model": "gpt-4o-mini", "capabilities": {"vision": False}}
    _profile(catalog, "llm")["models"] = [model]
    catalog_file.write_text(json.dumps(catalog), encoding="utf-8")

    response = admin.get("/api/settings/llm-options")

    menu = response.json()
    assert menu["active"] == {"profile_id": "llm-profile", "model_id": "llm-model"}
    [option] = menu["options"]
    assert option["model"] == "gpt-4o-mini"
    assert option["supports_vision"] is False
    assert not {"api_key", "base_url"} & set(option)
    assert "old-llm" not in response.text


@pytest.mark.parametrize("route", ["/api/settings", "/api/settings/catalog"])
def test_keys_are_masked_when_the_catalog_is_read(admin, catalog_file, make_catalog, route):
    catalog = make_catalog("old")
    _profile(catalog, "llm")["extra_headers"] = {"Authorization": "Bearer old-header-key"}
    catalog["connections"] = [{"id": "shared", "provider": "openai", "api_key": "old-shared-key"}]
    catalog_file.write_text(json.dumps(catalog), encoding="utf-8")

    response = admin.get(route)

    shown = response.json()["catalog"]
    assert _profile(shown, "llm")["base_url"] == "http://old-llm.example/v1"
    assert _profile(shown, "llm")["api_key"] == "***"
    assert _profile(shown, "llm")["extra_headers"] == {"Authorization": "***"}
    assert _profile(shown, "embedding")["api_key"] == "***"
    assert shown["connections"][0]["api_key"] == "***"
    for key in ("old-llm-key", "old-vectors-key", "old-header-key", "old-shared-key"):
        assert key not in response.text


def test_saved_catalog_is_stored_with_keys_and_answered_without(admin, catalog_file, make_catalog):
    response = admin.put("/api/settings/catalog", json={"catalog": make_catalog("new")})

    assert response.status_code == 200
    stored = _stored(catalog_file)
    shown = response.json()["catalog"]
    for service, address in [
        ("llm", "http://new-llm.example/v1"),
        ("embedding", "http://new-vectors.example/v1/embeddings"),
    ]:
        assert _profile(stored, service)["base_url"] == address
        assert _profile(shown, service) == {**_profile(stored, service), "api_key": "***"}
    assert _profile(stored, "llm")["api_key"] == "new-llm-key"
    assert _profile(stored, "llm")["models"][0]["model"] == "chat-new"
    assert _profile(stored, "embedding")["api_key"] == "new-vectors-key"
    assert _profile(stored, "embedding")["models"][0]["model"] == "vectors-new"
    assert "new-llm-key" not in response.text
    assert "new-vectors-key" not in response.text


def test_saving_unknown_search_provider_is_rejected(admin, catalog_file, make_catalog):
    admin.get("/api/settings/catalog")
    catalog = make_catalog("new")
    catalog["services"]["search"] = {
        "active_profile_id": "search-profile",
        "profiles": [
            {
                "id": "search-profile",
                "provider": "mistyped-search-provider",
                "models": [],
            }
        ],
    }
    before = catalog_file.read_bytes()

    response = admin.put("/api/settings/catalog", json={"catalog": catalog})

    assert response.status_code == 400
    assert "mistyped-search-provider" in response.json()["detail"]
    assert "search profile" in response.json()["detail"]
    assert catalog_file.read_bytes() == before


@pytest.mark.parametrize(
    ("method", "route"),
    [("PUT", "/api/settings/catalog"), ("POST", "/api/settings/tour/complete")],
)
def test_saving_a_masked_key_keeps_the_stored_one(admin, catalog_file, make_catalog, method, route):
    """The page only ever has the mask, and sends it back with every other change."""
    catalog = make_catalog("old")
    _profile(catalog, "llm")["extra_headers"] = {"Authorization": "Bearer old-header-key"}
    catalog_file.write_text(json.dumps(catalog), encoding="utf-8")
    draft = admin.get("/api/settings/catalog").json()["catalog"]
    _profile(draft, "llm")["name"] = "Renamed"

    response = admin.request(method, route, json={"catalog": draft})

    assert response.status_code == 200
    stored = _stored(catalog_file)
    assert _profile(stored, "llm")["name"] == "Renamed"
    assert _profile(stored, "llm")["api_key"] == "old-llm-key"
    assert _profile(stored, "llm")["extra_headers"] == {"Authorization": "Bearer old-header-key"}
    assert _profile(stored, "embedding")["api_key"] == "old-vectors-key"
    assert "old-llm-key" not in response.text
    assert "old-header-key" not in response.text


def test_applying_one_service_leaves_the_others_as_they_were(admin, catalog_file, make_catalog):
    catalog = make_catalog("old")
    catalog["services"]["stt"] = deepcopy(SPEECH)
    catalog_file.write_text(json.dumps(catalog), encoding="utf-8")
    before = admin.get("/api/settings/catalog").json()["catalog"]["services"]
    changed = deepcopy(SPEECH)
    changed["profiles"][0].update(base_url="https://new-stt.example/v1", api_key="new-stt-key")

    response = admin.post("/api/settings/apply/service", json={"service": "stt", "config": changed})

    assert response.status_code == 200
    stored = _stored(catalog_file)
    assert _profile(stored, "stt")["base_url"] == "https://new-stt.example/v1"
    assert _profile(stored, "stt")["api_key"] == "new-stt-key"
    assert _profile(stored, "llm")["name"] == "First llm provider"
    assert _profile(stored, "llm")["api_key"] == "old-llm-key"
    assert _profile(stored, "embedding")["api_key"] == "old-vectors-key"
    after = response.json()["catalog"]["services"]
    assert _profile(response.json()["catalog"], "stt")["api_key"] == "***"
    assert {name: after[name] for name in after if name != "stt"} == {
        name: before[name] for name in before if name != "stt"
    }


def test_full_disk_while_saving_keeps_the_previous_catalog(
    admin, catalog_file, make_catalog, monkeypatch
):
    admin.get("/api/settings/catalog")
    before = catalog_file.read_bytes()

    def disk_full(_descriptor: int) -> None:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as disk:
        disk.setattr("os.fsync", disk_full)
        with pytest.raises(OSError, match="No space left on device"):
            admin.put("/api/settings/catalog", json={"catalog": make_catalog("new")})

    assert catalog_file.read_bytes() == before
    assert not list(catalog_file.parent.glob(".model_catalog.json.*"))


@pytest.mark.real_llm_resolver
def test_denied_file_access_is_explained_and_changes_nothing(
    admin, catalog_file, make_catalog, ask_models, monkeypatch
):
    """Another program can hold the file open; the administrator learns what to check and retries."""
    old = ask_models()
    client = get_llm_client()
    before = catalog_file.read_bytes()
    draft = {"catalog": make_catalog("new")}
    replace = os.replace

    def held_open(source, target):
        if os.fspath(target) == str(catalog_file):
            raise PermissionError(13, "Access denied: private diagnostic", str(target))
        return replace(source, target)

    with monkeypatch.context() as disk:
        disk.setattr("os.replace", held_open)
        response = admin.put("/api/settings/catalog", json=draft)

    assert response.status_code == 503
    assert "service account" in response.json()["detail"]
    assert "private diagnostic" not in response.text
    assert str(catalog_file.parent) not in response.text
    assert catalog_file.read_bytes() == before
    assert not list(catalog_file.parent.glob(".model_catalog.json.*"))
    assert ask_models() == old
    assert get_llm_client() is client

    assert admin.put("/api/settings/catalog", json=draft).status_code == 200
    assert _profile(_stored(catalog_file), "llm")["models"][0]["model"] == "chat-new"
    assert ask_models() != old


def test_a_stored_unknown_search_provider_makes_web_search_unavailable(
    admin, catalog_file, make_catalog
):
    catalog = make_catalog("old")
    catalog["services"]["search"] = {
        "active_profile_id": "search-profile",
        "profiles": [
            {"id": "search-profile", "provider": "mistyped-search-provider", "models": []}
        ],
    }
    catalog_file.write_text(json.dumps(catalog), encoding="utf-8")

    response = admin.get("/api/tools")

    assert response.status_code == 200
    [web_search] = [tool for tool in response.json()["tools"] if tool["name"] == "web_search"]
    assert web_search["available"] is False
    assert web_search["unavailable_reason"] == "search_provider_unsupported"
