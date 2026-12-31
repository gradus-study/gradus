# Modified by the Gradus project, 2026.
"""Server-owned runtime binding shared by every agentic pipeline."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from deeptutor.core.context import UnifiedContext


def bind_workspace_tool_runtime(
    tool_name: str,
    args: dict[str, Any],
    context: UnifiedContext,
    *,
    fallback_task_dir: Path | None = None,
    sandbox_user_id: str = "",
) -> dict[str, Any]:
    """Inject workspace paths and sandbox mounts from trusted turn context."""

    kwargs = dict(args)
    workspace = context.runtime.workspace
    task_dir = Path(workspace.output_dir) if workspace is not None else fallback_task_dir

    if tool_name.startswith("workspace_") and workspace is not None:
        kwargs["_workspace_id"] = workspace.workspace_id
        kwargs["_language"] = context.language or "en"

    if tool_name == "exec":
        from deeptutor.services.sandbox import Mount
        from deeptutor.services.session.workspace_execution import prepare_workspace_execution_env

        if sandbox_user_id:
            kwargs["_sandbox_user_id"] = sandbox_user_id
        if task_dir is None:
            return kwargs

        workdir = task_dir / "exec"
        workdir.mkdir(parents=True, exist_ok=True)
        state_dir = task_dir / ".deeptutor" / "execution"
        kwargs["_sandbox_workdir"] = str(workdir)
        kwargs["_sandbox_internal_root"] = str(state_dir)
        if tool_name == "exec":
            kwargs["_sandbox_code_workdir"] = str(workdir)
            kwargs["_sandbox_source_dir"] = str(state_dir / "exec_calls")
        kwargs["_sandbox_env"] = prepare_workspace_execution_env(
            task_dir,
            workspace_root=workspace.root if workspace is not None else None,
        )
        mounts = [
            Mount(host_path=str(workdir), sandbox_path=str(workdir), read_only=False),
            Mount(host_path=str(state_dir), sandbox_path=str(state_dir), read_only=False),
        ]
        if workspace is not None:
            mounts.insert(
                0,
                Mount(
                    host_path=workspace.root,
                    sandbox_path=workspace.root,
                    read_only=True,
                ),
            )
            kwargs["_workspace_id"] = workspace.workspace_id
            kwargs["_workspace_root"] = workspace.root
        kwargs["_sandbox_mounts"] = tuple(mounts)
        return kwargs

    return kwargs


def fallback_task_dir_from_metadata(
    context: UnifiedContext,
    *,
    feature: str,
) -> Path | None:
    """Resolve the legacy direct-call turn directory when no runtime exists."""

    turn_id = str((context.metadata or {}).get("turn_id") or "").strip()
    if not turn_id:
        return None
    from deeptutor.services.path_service import get_path_service

    return get_path_service().get_task_workspace(feature, turn_id)


__all__ = [
    "bind_workspace_tool_runtime",
    "fallback_task_dir_from_metadata",
]
