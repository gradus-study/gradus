# Modified by the Gradus project, 2026.
"""User-selected content workspace.

Durable private data (settings, databases, knowledge bases, logs, and
presentation snapshots) remains owned by ``PathService``. Short-lived sandbox
state uses a protected ``.deeptutor`` directory below each turn output so the
isolated sidecar can access it; workspace tools and artifact discovery hide it.
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .models import WorkspaceError, WorkspaceItem
    from .service import ContentWorkspaceService, WorkspaceBinding, get_content_workspace_service

__all__ = [
    "ContentWorkspaceService",
    "WorkspaceBinding",
    "WorkspaceError",
    "WorkspaceItem",
    "get_content_workspace_service",
]


def __getattr__(name: str):
    if name == "WorkspaceError" or name == "WorkspaceItem":
        from .models import WorkspaceError, WorkspaceItem

        return {"WorkspaceError": WorkspaceError, "WorkspaceItem": WorkspaceItem}[name]
    if name in {"ContentWorkspaceService", "WorkspaceBinding", "get_content_workspace_service"}:
        from .service import (
            ContentWorkspaceService,
            WorkspaceBinding,
            get_content_workspace_service,
        )

        return {
            "ContentWorkspaceService": ContentWorkspaceService,
            "WorkspaceBinding": WorkspaceBinding,
            "get_content_workspace_service": get_content_workspace_service,
        }[name]
    raise AttributeError(name)
