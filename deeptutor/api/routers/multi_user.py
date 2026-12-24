# Modified by the Gradus project, 2026.
"""Admin APIs for the optional multi-user layer."""

# grant and reset one account to it; the per-user grant read reports whether the
# account follows the default or has its own file.

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from deeptutor.access.grants import (
    has_individual_grant,
    load_grant,
    normalize_grant,
    validate_grant,
)
from deeptutor.access.models import is_owner_bound
from deeptutor.api.routers.auth import require_admin
from deeptutor.modules.catalog import module_enabled
from deeptutor.multi_user.audit import log_admin_action
from deeptutor.multi_user.identity import (
    get_user_by_id,
    list_user_info,
)
from deeptutor.multi_user.knowledge_access import admin_kb_base_dir
from deeptutor.multi_user.paths import get_admin_path_service
from deeptutor.services.config.model_catalog import ModelCatalogService

logger = logging.getLogger(__name__)

router = APIRouter()


class GrantPayload(BaseModel):
    grant: dict[str, Any]


@router.post("/users/{user_id}/enable")
async def enable_user(user_id: str, _: object = Depends(require_admin)) -> dict[str, bool]:
    from deeptutor.access.provisioning import ProvisioningError
    from deeptutor.multi_user.identity import set_disabled

    try:
        enabled = await asyncio.to_thread(set_disabled, user_id, False)
    except ProvisioningError:
        raise HTTPException(
            status_code=503, detail="Account enable failed; retry required"
        ) from None
    if not enabled:
        raise HTTPException(status_code=404, detail="User not found")
    log_admin_action("enable_user", target_user_id=user_id, summary={"disabled": False})
    return {"enabled": True}


def _admin_catalog_summary() -> dict[str, list[dict[str, Any]]]:
    catalog = ModelCatalogService(
        path=get_admin_path_service().get_settings_file("model_catalog")
    ).load()
    out: dict[str, list[dict[str, Any]]] = {"llm": []}
    for service, state in (catalog.get("services") or {}).items():
        if service not in out:
            continue
        for profile in state.get("profiles", []) or []:
            if is_owner_bound(profile):
                # Bound to one person's OAuth identity, so it is not assignable.
                # Listing it here would offer admins a grant the server drops.
                continue
            profile_id = str(profile.get("id") or "")
            models = []
            for model in profile.get("models", []) or []:
                from deeptutor.services.config.provider_links import resolve_profile_provider

                try:
                    effective = resolve_profile_provider(catalog, service, profile, model)
                except ValueError:
                    continue
                if is_owner_bound(effective):
                    continue
                models.append(
                    {
                        "model_id": model.get("id", ""),
                        "name": model.get("name") or model.get("model") or model.get("id"),
                        "model": model.get("model", ""),
                    }
                )
            if profile.get("models") and not models:
                continue
            out[service].append(
                {
                    "profile_id": profile_id,
                    "name": profile.get("name") or profile_id,
                    "models": models,
                }
            )
    return out


def _admin_kb_summary() -> list[dict[str, Any]]:
    if not module_enabled("knowledge"):
        return []
    from deeptutor.knowledge.manager import KnowledgeBaseManager

    manager = KnowledgeBaseManager(base_dir=str(admin_kb_base_dir()))
    return [
        {
            "resource_id": f"admin:kb:{name}",
            "name": name,
            "source": "admin",
        }
        for name in manager.list_knowledge_bases()
    ]


def _admin_skill_summary() -> list[dict[str, Any]]:
    from deeptutor.services.skill.service import get_admin_skill_service

    service = get_admin_skill_service()
    return [item.to_dict() for item in service.list_skills()]


def _require_assignable_user(user_id: str) -> tuple[str, dict[str, Any]]:
    user_record = get_user_by_id(user_id)
    if user_record is None:
        raise HTTPException(status_code=404, detail="User not found")
    username, record = user_record
    if str(record.get("role") or "user") == "admin":
        raise HTTPException(
            status_code=403,
            detail="Admin users use the main workspace and cannot receive assignments.",
        )
    return username, record


async def _require_casdoor_editor(payload: object) -> None:
    """Require live Casdoor management authority before grant provisioning."""
    from deeptutor.access.account import Principal
    from deeptutor.access.entry import Action, Forbidden, Resource, ResourceType, arequire

    user_id = getattr(payload, "user_id", "")
    if not isinstance(user_id, str) or not user_id:
        raise HTTPException(status_code=403, detail="Casdoor management authorization denied")
    principal = Principal(user_id, str(getattr(payload, "username", "")))
    try:
        await arequire(principal, Action.manage, Resource(ResourceType.system, "*"))
    except Forbidden as exc:
        raise HTTPException(
            status_code=403,
            detail="Casdoor management authorization denied",
        ) from exc


@router.get("/admin/resources")
async def admin_resources(_: object = Depends(require_admin)) -> dict[str, Any]:
    """Everything an admin can assign to a user: models, KBs, skills, and
    the tool surface (system tools + MCP tools)."""
    from deeptutor.api.utils.tool_options import build_tool_options

    tool_options = await build_tool_options()
    return {
        "models": _admin_catalog_summary(),
        "knowledge_bases": _admin_kb_summary(),
        "skills": _admin_skill_summary(),
        "tools": tool_options["tools"],
        "mcp_tools": tool_options["mcp_tools"],
    }


@router.get("/users/{user_id}/grants")
async def get_user_grants(user_id: str, _: object = Depends(require_admin)) -> dict[str, Any]:
    await _require_casdoor_editor(_)
    _require_assignable_user(user_id)
    return {
        "grant": await asyncio.to_thread(load_grant, user_id),
        "uses_default_grant": not (await asyncio.to_thread(has_individual_grant, user_id)),
    }


@router.put("/users/{user_id}/grants")
async def put_user_grants(
    user_id: str,
    payload: GrantPayload,
    _: object = Depends(require_admin),
) -> dict[str, Any]:
    await _require_casdoor_editor(_)
    _require_assignable_user(user_id)
    try:
        grant = normalize_grant(user_id, payload.grant)
        validate_grant(grant)
        from deeptutor.access.casdoor_grants import save_grant as save_casdoor_grant

        grant = save_casdoor_grant(user_id, grant, actor=_.user_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    log_admin_action(
        "grant_set",
        target_user_id=user_id,
        summary={
            "model_count": len(grant.get("models", {}).get("llm", []) or []),
            "kb_count": len(grant.get("knowledge_bases", []) or []),
            "skill_count": len(grant.get("skills", []) or []),
            "enabled_tools": grant.get("enabled_tools"),
            "mcp_tool_count": (
                None if grant.get("mcp_tools") is None else len(grant.get("mcp_tools") or [])
            ),
            "exec_enabled": grant.get("exec_enabled"),
        },
    )
    return {"grant": grant}


class DefaultGrantEndpoints:
    """Admin routes for the grant inherited by users without their own file.

    Route handlers live on a class rather than as new module-level functions.
    """

    def __init__(self, api_router: APIRouter) -> None:
        add = api_router.add_api_route
        add(
            "/users/{user_id}/grants",
            self.reset_user_grant,
            methods=["DELETE"],
            name="reset_user_grant",
        )
        add(
            "/admin/default-grant",
            self.get_default_grant,
            methods=["GET"],
            name="get_default_grant",
        )
        add(
            "/admin/default-grant",
            self.put_default_grant,
            methods=["PUT"],
            name="put_default_grant",
        )

    async def reset_user_grant(
        self,
        user_id: str,
        _: object = Depends(require_admin),
    ) -> dict[str, Any]:
        """Delete a user's own grant so the account follows the default again."""
        await _require_casdoor_editor(_)
        _require_assignable_user(user_id)
        from deeptutor.access.casdoor_grants import reset_grant

        removed = reset_grant(user_id, actor=_.user_id)
        log_admin_action(
            "grant_reset_to_default",
            target_user_id=user_id,
            summary={"removed_individual_grant": removed},
        )
        return {
            "grant": await asyncio.to_thread(load_grant, user_id),
            "uses_default_grant": not (await asyncio.to_thread(has_individual_grant, user_id)),
            "removed": removed,
        }

    async def get_default_grant(
        self,
        _: object = Depends(require_admin),
    ) -> dict[str, Any]:
        """The grant inherited by every assignable account without its own file."""
        await _require_casdoor_editor(_)
        from deeptutor.access.casdoor_grants import load_default_grant

        return load_default_grant()

    async def put_default_grant(
        self,
        payload: GrantPayload,
        _: object = Depends(require_admin),
    ) -> dict[str, Any]:
        """Replace the default grant; validation matches a per-user grant."""
        await _require_casdoor_editor(_)
        try:
            grant = normalize_grant("__default__", payload.grant)
            validate_grant(grant)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        from deeptutor.access.casdoor_grants import save_default_grant

        grant = save_default_grant(grant, actor=_.user_id)
        log_admin_action(
            "default_grant_set",
            summary={
                "model_count": len(grant.get("models", {}).get("llm", []) or []),
                "kb_count": len(grant.get("knowledge_bases", []) or []),
                "skill_count": len(grant.get("skills", []) or []),
                "enabled_tools": grant.get("enabled_tools"),
                "mcp_tool_count": (
                    None if grant.get("mcp_tools") is None else len(grant.get("mcp_tools") or [])
                ),
                "exec_enabled": grant.get("exec_enabled"),
            },
        )
        return {"grant": grant, "configured": True}


DefaultGrantEndpoints(router)


@router.get("/users")
async def multi_user_list_users(_: object = Depends(require_admin)) -> dict[str, Any]:
    return {"users": list_user_info()}
