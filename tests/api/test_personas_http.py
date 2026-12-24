"""The personas HTTP contract: what a name means, and when it conflicts.

Exercised through the app, not by calling the handlers, so the request models
and their status codes are part of what is checked.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from deeptutor.api.routers import personas as router
from deeptutor.services.persona import PersonaService
from deeptutor.services.settings import persona_default


class _FakePathService:
    def __init__(self, root: Path) -> None:
        self._root = root

    def get_settings_file(self, name: str) -> Path:
        return self._root / f"{name}.json"


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    root = tmp_path / "personas"
    service = PersonaService(root=root)
    monkeypatch.setattr(router, "get_persona_service", lambda: service)
    # Reading the preset directory itself: no admin overlay to merge.
    monkeypatch.setattr(router, "_admin_persona_service", lambda: PersonaService(root=root))
    monkeypatch.setattr(
        persona_default, "get_path_service", lambda: _FakePathService(tmp_path / "settings")
    )
    (tmp_path / "settings").mkdir(parents=True, exist_ok=True)
    app = FastAPI()
    app.include_router(router.router, prefix="/api")
    return TestClient(app)


def test_a_legacy_name_that_is_taken_is_a_conflict(client: TestClient) -> None:
    """An old client POSTs a slug; a second one must not silently make a copy."""
    first = client.post("/api/personas", json={"name": "patient-tutor", "content": "Warm."})
    assert first.status_code == 200
    assert first.json()["name"] == "patient-tutor"

    again = client.post("/api/personas", json={"name": "patient-tutor", "content": "Other."})
    assert again.status_code == 409
    assert len(client.get("/api/personas").json()["personas"]) == 1


def test_a_display_name_pins_the_slug_it_came_with(client: TestClient) -> None:
    created = client.post(
        "/api/personas",
        json={"name": "patient-tutor", "display_name": "Patient Tutor", "content": "Warm."},
    )
    assert created.status_code == 200
    assert created.json()["name"] == "patient-tutor"
    assert created.json()["display_name"] == "Patient Tutor"

    clash = client.post(
        "/api/personas",
        json={"name": "patient-tutor", "display_name": "Another Tutor", "content": "Warm."},
    )
    assert clash.status_code == 409


def test_a_free_text_name_gets_a_generated_id(client: TestClient) -> None:
    body = {"name": "错题陪练", "display_name": "错题陪练", "content": "说话直但不凶。"}
    first = client.post("/api/personas", json=body)
    assert first.status_code == 200
    assert first.json()["display_name"] == "错题陪练"
    assert first.json()["name"].startswith("persona-")

    # The same title again is a second persona, not a clash: the id is ours.
    second = client.post("/api/personas", json=body)
    assert second.status_code == 200
    assert second.json()["name"] != first.json()["name"]


@pytest.mark.parametrize(
    "body",
    [
        {"name": "   "},
        {"name": "slow-one", "display_name": "   "},
    ],
)
def test_a_blank_name_is_rejected(client: TestClient, body: dict[str, str]) -> None:
    """A name of spaces would publish a card that can only show the id."""
    assert client.post("/api/personas", json=body).status_code == 422


def test_an_empty_display_name_cannot_erase_a_name(client: TestClient) -> None:
    client.post("/api/personas", json={"name": "slow-one", "display_name": "Slow One"})
    response = client.put("/api/personas/slow-one", json={"display_name": "  "})
    assert response.status_code == 422
    assert client.get("/api/personas/slow-one").json()["display_name"] == "Slow One"


def test_the_default_follows_a_rename_and_is_cleared_by_a_delete(client: TestClient) -> None:
    client.post("/api/personas", json={"name": "slow-one", "content": "Slow."})
    persona_default.persona_default_settings.save("slow-one")

    renamed = client.put("/api/personas/slow-one", json={"rename_to": "slow-two"})
    assert renamed.status_code == 200
    assert persona_default.persona_default_settings.default_persona() == "slow-two"

    assert client.delete("/api/personas/slow-two").status_code == 200
    assert persona_default.persona_default_settings.default_persona() == ""


def test_another_personas_rename_leaves_the_default_alone(client: TestClient) -> None:
    client.post("/api/personas", json={"name": "slow-one", "content": "Slow."})
    client.post("/api/personas", json={"name": "quick-one", "content": "Quick."})
    persona_default.persona_default_settings.save("slow-one")

    client.put("/api/personas/quick-one", json={"rename_to": "quick-two"})
    assert persona_default.persona_default_settings.default_persona() == "slow-one"

    client.delete("/api/personas/quick-two")
    assert persona_default.persona_default_settings.default_persona() == "slow-one"
