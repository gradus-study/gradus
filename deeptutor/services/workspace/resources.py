# Modified by the Gradus project, 2026.
"""Workspace resource selections. Missing/null selections preserve legacy access.

Selections reference account-owned catalogs; they never contain credentials or
grant access to another account. Runtime consumers apply them after user grants.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import logging
from typing import Iterator

from pydantic import BaseModel, ConfigDict, Field, StrictStr, field_validator

logger = logging.getLogger(__name__)


class WorkspaceResources(BaseModel):
    model_config = ConfigDict(extra="forbid")

    skills: list[StrictStr] | None = Field(default=None, max_length=1000)
    mcp: list[StrictStr] | None = Field(default=None, max_length=1000)
    knowledge_bases: list[StrictStr] | None = Field(default=None, max_length=1000)

    @field_validator("skills", "mcp", "knowledge_bases")
    @classmethod
    def clean_ids(cls, values):
        if values is None:
            return None
        if any(not value.strip() or len(value) > 512 for value in values):
            raise ValueError("Resource IDs must contain 1 to 512 characters.")
        return list(dict.fromkeys(value.strip() for value in values))


#: What the running turn picked, as ``{kind: [id, ...]}``. Empty means the
#: conversation picked nothing and inherits the workspace selection.
_turn_selection: ContextVar[dict[str, list[str]]] = ContextVar(
    "turn_resource_selection", default={}
)


@contextmanager
def turn_resource_selection(
    *, skills: list[str] | None = None, mcp: list[str] | None = None
) -> Iterator[None]:
    """Narrow the running turn to the skills and MCP servers it selected.

    A turn selection only ever intersects the workspace allowlist: the composer
    lets a conversation read less than its workspace permits, never more. An
    empty (or absent) selection is "inherit", which is what every caller that
    has no picker sends.
    """
    narrowed = {
        kind: list(dict.fromkeys(values))
        for kind, values in (("skills", skills), ("mcp", mcp))
        if values
    }
    token = _turn_selection.set(narrowed)
    try:
        yield
    finally:
        _turn_selection.reset(token)


def _narrow_to_turn(resources: WorkspaceResources) -> WorkspaceResources:
    selection = _turn_selection.get()
    if not selection:
        return resources
    data = resources.model_dump()
    for kind, picked in selection.items():
        allowed = data.get(kind)
        # ``None`` in the workspace row means "everything"; otherwise it is the
        # ceiling this turn's pick is clipped to.
        data[kind] = picked if allowed is None else [v for v in picked if v in set(allowed)]
    return WorkspaceResources.model_validate(data)


def current_resources() -> WorkspaceResources:
    return _narrow_to_turn(WorkspaceResources())




def mcp_metadata_candidates(
    owner_id: str, *, tolerate_deployment_failure: bool = False
) -> list[dict]:
    """Configured server metadata, independent of tool discovery and grants."""
    from deeptutor.services.mcp.config import MCPConfig, load_mcp_config
    from deeptutor.services.mcp.user_config import load_user_mcp_config

    if tolerate_deployment_failure:
        try:
            shared = load_mcp_config(strict=True)
        except (OSError, ValueError):
            logger.warning("Deployment MCP metadata unavailable; omitting deployment servers")
            shared = MCPConfig()
    else:
        shared = load_mcp_config()
    loaded = load_user_mcp_config(owner_id)
    if loaded.read_error is not None:
        raise loaded.read_error
    owned = loaded.config
    return [
        {"id": f"{source}:{name}", "name": name, "source": source, "available": cfg.enabled}
        for source, config in (("deployment", shared), ("account", owned))
        for name, cfg in config.servers.items()
    ]


def resource_catalog(*, workspace_id: str = "") -> dict:
    from deeptutor.access.tools import mcp_server_metadata
    from deeptutor.multi_user.paths import current_owner_id
    from deeptutor.services.skill.runtime import skill_sources
    from deeptutor.services.workspace.knowledge import knowledge_catalog

    skills = []
    seen = set()
    for service, allowed, source in skill_sources(workspace_id=workspace_id):
        for info in service.list_skills():
            if info.name in seen or (allowed is not None and info.name not in allowed):
                continue
            seen.add(info.name)
            skills.append(
                {
                    "id": info.name,
                    "name": info.name,
                    "description": info.description,
                    "source": source,
                }
            )

    mcp = mcp_server_metadata(current_owner_id())
    return {"skills": skills, "mcp": mcp, "knowledge_bases": knowledge_catalog()}
