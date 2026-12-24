"""Personas carry a free-text display name; the slug stays an internal id."""

from __future__ import annotations

from pathlib import Path

import pytest

from deeptutor.services.persona.service import (
    InvalidPersonaNameError,
    PersonaExistsError,
    PersonaService,
)


@pytest.fixture
def service(tmp_path: Path) -> PersonaService:
    return PersonaService(root=tmp_path / "personas")


def test_a_chinese_display_name_gets_an_opaque_slug(service: PersonaService) -> None:
    """The UI never shows the slug, so it only has to be stable and safe."""
    info = service.create(
        "错题陪练", "盯着错题追问的学长", "说话直但不凶。", display_name="错题陪练"
    )

    assert info.display_name == "错题陪练"
    assert info.name != "错题陪练"
    assert info.name.startswith("persona-")
    assert service.get_detail(info.name).display_name == "错题陪练"


def test_an_ascii_display_name_keeps_a_readable_slug(service: PersonaService) -> None:
    info = service.create("Patient Tutor", "Warm and slow", "body", display_name="Patient Tutor")

    assert info.name == "patient-tutor"
    assert info.display_name == "Patient Tutor"


def test_duplicate_display_names_get_distinct_ids(service: PersonaService) -> None:
    first = service.create("慢一点", "a", "body", display_name="慢一点")
    second = service.create("慢一点", "b", "body", display_name="慢一点")

    assert first.name != second.name
    assert service.get_detail(second.name).display_name == "慢一点"


def test_editing_the_display_name_keeps_the_slug(service: PersonaService) -> None:
    created = service.create("错题陪练", "a", "body", display_name="错题陪练")

    updated = service.update(created.name, display_name="错题陪练（副本）")

    assert updated.name == created.name
    assert updated.display_name == "错题陪练（副本）"
    assert service.get_detail(created.name).description == "a"


def test_listing_and_context_use_the_display_name(service: PersonaService) -> None:
    service.create("慢一点", "陪你慢慢学", "从不催促。", display_name="慢一点")

    assert [p.display_name for p in service.list_personas()] == ["慢一点"]
    assert "### Persona: 慢一点" in service.load_for_context(service.list_personas()[0].name)


def test_the_legacy_slug_only_call_is_unchanged(service: PersonaService) -> None:
    info = service.create("patient-tutor", "Warm", "body")

    assert info.name == "patient-tutor"
    assert info.display_name == ""
    assert info.to_dict()["display_name"] == "patient-tutor"
    with pytest.raises(InvalidPersonaNameError):
        service.create("Has Spaces", "d", "b")
    with pytest.raises(PersonaExistsError):
        service.create("patient-tutor", "again", "body")


def test_a_slug_shaped_name_pins_the_id_and_conflicts(service: PersonaService) -> None:
    """A caller that already knows the id keeps the old collision behaviour."""
    info = service.create("patient-tutor", "Warm", "body", display_name="Patient Tutor")

    assert info.name == "patient-tutor"
    assert info.display_name == "Patient Tutor"
    with pytest.raises(PersonaExistsError):
        service.create("patient-tutor", "Other", "body", display_name="Another Tutor")


def test_two_tabs_creating_one_name_conflict(
    service: PersonaService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The directory appears after the free-slug check: still a 409, not a 500."""
    normalize = service._normalize_content

    def racing(name: str, description: str, content: str, display_name: str | None = None) -> str:
        (service.root / name).mkdir(parents=True, exist_ok=True)
        return normalize(name, description, content, display_name)

    monkeypatch.setattr(service, "_normalize_content", racing)
    with pytest.raises(PersonaExistsError):
        service.create("慢一点", "a", "body", display_name="慢一点")


def test_a_blank_display_name_is_refused(service: PersonaService) -> None:
    created = service.create("慢一点", "a", "body", display_name="慢一点")

    with pytest.raises(InvalidPersonaNameError):
        service.create("patient-tutor", "a", "body", display_name="   ")
    with pytest.raises(InvalidPersonaNameError):
        service.update(created.name, display_name="")
    assert service.get_detail(created.name).display_name == "慢一点"
