# Modified by the Gradus project, 2026.
"""Which address, key and model the next request uses after the catalog was saved."""

from __future__ import annotations

import json

import pytest

from deeptutor.services.embedding.client import get_embedding_client
from deeptutor.services.llm.client import get_llm_client
from deeptutor.services.llm.config import get_llm_config

pytestmark = [pytest.mark.no_account, pytest.mark.real_llm_resolver]


def _requests(tag: str) -> list[tuple[str, str, str]]:
    chat = (f"http://{tag}-llm.example/v1/chat/completions", f"Bearer {tag}-llm-key", f"chat-{tag}")
    vectors = f"http://{tag}-vectors.example/v1/embeddings"
    return [chat, chat, (vectors, f"Bearer {tag}-vectors-key", f"vectors-{tag}")]


def test_saved_catalog_is_used_by_the_next_request(admin, catalog_file, make_catalog, ask_models):
    assert ask_models() == _requests("old")

    response = admin.put("/api/settings/catalog", json={"catalog": make_catalog("new")})

    assert response.status_code == 200
    assert ask_models() == _requests("new")


def test_new_key_for_the_same_address_is_used_by_the_next_request(
    admin, catalog_file, make_catalog, ask_models
):
    ask_models()
    llm = make_catalog("old")["services"]["llm"]
    llm["profiles"][0]["api_key"] = "replacement-key"

    admin.post("/api/settings/apply/service", json={"service": "llm", "config": llm})

    chat, _, vectors = _requests("old")
    chat = (chat[0], "Bearer replacement-key", chat[2])
    assert ask_models() == [chat, chat, vectors]


def test_finishing_the_tour_applies_its_catalog(admin, catalog_file, make_catalog, ask_models):
    tour = catalog_file.with_name(".tour_cache.json")
    tour.write_text('{"status": "running", "kept": 1}', encoding="utf-8")
    assert ask_models() == _requests("old")

    response = admin.post("/api/settings/tour/complete", json={"catalog": make_catalog("new")})

    body = response.json()
    assert body["status"] == "completed"
    assert body["runtime"]["catalog_path"] == str(catalog_file)
    assert json.loads(tour.read_text(encoding="utf-8")) == {
        "status": "completed",
        "kept": 1,
        "launch_at": body["launch_at"],
        "redirect_at": body["redirect_at"],
    }
    assert ask_models() == _requests("new")


@pytest.mark.parametrize("save", ["whole-catalog", "one-service", "tour"])
def test_saving_without_a_change_keeps_connections_open(admin, catalog_file, as_user, save):
    """Replacing the clients drops the answers that are being written at that moment."""
    shown = admin.get("/api/settings/catalog").json()["catalog"]
    with as_user("boss", role="admin"):
        before = (get_llm_config(), get_llm_client(), get_embedding_client())

    if save == "whole-catalog":
        response = admin.put("/api/settings/catalog", json={"catalog": shown})
        assert response.json() == {"catalog": shown}
    elif save == "one-service":
        body = {"service": "llm", "config": shown["services"]["llm"]}
        response = admin.post("/api/settings/apply/service", json=body)
        assert response.json()["catalog"] == shown
    else:
        response = admin.post("/api/settings/tour/complete")
        assert response.json()["status"] == "completed"

    with as_user("boss", role="admin"):
        after = (get_llm_config(), get_llm_client(), get_embedding_client())
    assert [new is old for new, old in zip(after, before, strict=True)] == [True, True, True]
