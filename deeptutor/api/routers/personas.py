# Modified by the Gradus project, 2026.
"""
Personas API Router
===================

CRUD endpoints for user-authored PERSONA.md files stored under
``data/user/workspace/personas/<name>/PERSONA.md``.

Personas are behaviour/voice presets, not capability skills: admin-authored
personas are visible to every user as read-only deployment presets (no grant
mechanism — a persona carries no privileged workflow, only style guidance).
Users create and manage their own personas in their own workspace; a user
persona shadows an admin persona of the same name.

Mounted at ``/api/personas``.
"""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, StringConstraints

from deeptutor.multi_user.paths import get_admin_path_service
from deeptutor.services.i18n import t
from deeptutor.services.persona import (
    InvalidPersonaNameError,
    PersonaExistsError,
    PersonaNotFoundError,
    PersonaService,
    get_persona_service,
)

logger = logging.getLogger(__name__)

router = APIRouter()

# A name made only of spaces is not a name: it would publish a persona whose
# card can only show the generated id. Applies to the slug and to the
# display name alike.
_PersonaText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]


class CreatePersonaRequest(BaseModel):
    """Without ``display_name``, ``name`` keeps its legacy meaning: the slug.

    A taken slug is a 409, exactly as before. With ``display_name`` set the
    display text is free-form (any language); ``name`` still pins the slug
    when it is a valid one, and otherwise the service derives a free id from
    the display name.
    """

    name: _PersonaText
    display_name: _PersonaText | None = None
    description: str = ""
    content: str = ""


class UpdatePersonaRequest(BaseModel):
    description: str | None = None
    content: str | None = None
    rename_to: str | None = None
    # ``None`` leaves the display name alone; an empty one would silently
    # revert the persona to showing its id.
    display_name: _PersonaText | None = None


def _follow_default(old_slug: str, new_slug: str) -> None:
    """Keep the stored default pointing at a live persona.

    ``new_slug`` empty clears it. The persona write has already succeeded, so
    a settings failure is logged rather than reported as a failed edit.
    """
    from deeptutor.services.settings.persona_default import persona_default_settings

    try:
        if persona_default_settings.default_persona() == old_slug:
            persona_default_settings.save(new_slug)
    except OSError:
        logger.warning("Could not retarget the default persona from %s", old_slug, exc_info=True)


def _admin_persona_service() -> PersonaService:
    return PersonaService(root=get_admin_path_service().get_workspace_dir() / "personas")


def _persona_presets(service: PersonaService) -> PersonaService | None:
    """The read-only deployment presets, unless ``service`` already holds them.

    ``None`` means the caller is reading the very directory the presets live in
    — the admin on their account-level workspace — where merging would only
    duplicate every row. Deciding that on ``user.is_admin`` instead took "the
    caller is an admin" to mean "the caller is reading the preset directory",
    which stopped being true once each workspace got its own personas
    directory: inside an explicit workspace an admin saw nothing but Default
    while a non-admin on the same workspace saw every preset (#1534).
    """
    presets = _admin_persona_service()
    if presets.root.resolve() == service.root.resolve():
        return None
    return presets


@router.get("/personas")
async def list_personas() -> dict[str, list[dict[str, object]]]:
    service = get_persona_service()
    own = [info.to_dict() for info in service.list_personas()]
    presets = _persona_presets(service)
    if presets is None:
        return {"personas": own}
    own_names = {item["name"] for item in own}
    merged = list(own)
    for preset in presets.list_personas():
        if preset.name in own_names:
            continue
        entry = preset.to_dict()
        entry.update({"source": "admin", "read_only": True})
        merged.append(entry)
    return {"personas": merged}


@router.get("/personas/{name}")
async def get_persona(name: str) -> dict[str, object]:
    service = get_persona_service()
    try:
        return service.get_detail(name).to_dict()
    except PersonaNotFoundError:
        pass
    except InvalidPersonaNameError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    presets = _persona_presets(service)
    if presets is not None:
        try:
            detail = presets.get_detail(name).to_dict()
            detail.update({"source": "admin", "read_only": True})
            return detail
        except (PersonaNotFoundError, InvalidPersonaNameError):
            pass
    raise HTTPException(status_code=404, detail=t("api.persona_not_found", name=name))


@router.post("/personas")
async def create_persona(payload: CreatePersonaRequest) -> dict[str, object]:
    service = get_persona_service()
    try:
        info = service.create(
            name=payload.name,
            description=payload.description,
            content=payload.content,
            display_name=payload.display_name,
        )
        return info.to_dict()
    except PersonaExistsError:
        raise HTTPException(
            status_code=409,
            detail=t("api.persona_already_exists", name=payload.name),
        )
    except InvalidPersonaNameError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.put("/personas/{name}")
async def update_persona(name: str, payload: UpdatePersonaRequest) -> dict[str, object]:
    service = get_persona_service()
    try:
        info = service.update(
            name,
            description=payload.description,
            content=payload.content,
            rename_to=payload.rename_to,
            display_name=payload.display_name,
        )
        # A rename moves the id; the user's default follows it instead of
        # silently pointing at a directory that no longer exists.
        _follow_default(name, info.name)
        return info.to_dict()
    except PersonaNotFoundError:
        raise HTTPException(status_code=404, detail=t("api.persona_not_found", name=name))
    except PersonaExistsError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except InvalidPersonaNameError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/personas/{name}")
async def delete_persona(name: str) -> dict[str, str]:
    service = get_persona_service()
    try:
        service.delete(name)
        _follow_default(name, "")
        return {"status": "deleted", "name": name}
    except PersonaNotFoundError:
        raise HTTPException(status_code=404, detail=t("api.persona_not_found", name=name))
    except InvalidPersonaNameError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
