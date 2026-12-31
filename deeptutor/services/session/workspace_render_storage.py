# Modified by the Gradus project, 2026.
"""Inspect and clean generated chat output files without touching chat media."""

from __future__ import annotations

import hashlib
from pathlib import Path, PurePosixPath

from .workspace_models import WorkspaceError, WorkspaceItem
from .workspace_runtime import ContentWorkspaceService


def _chat_exec_output(
    service: ContentWorkspaceService, workspace_id: str, item_id: str
) -> tuple[Path, WorkspaceItem]:
    _, item = service.resolve_published_item(workspace_id, item_id)
    parts = PurePosixPath(item.relative_path).parts
    direct_chat_output = (
        len(parts) == 5 and parts[:2] == ("outputs", "chat") and parts[3].startswith("turn_")
    )
    direct_exec_output = (
        len(parts) == 6
        and parts[:2] == ("outputs", "chat")
        and parts[3].startswith("turn_")
        and parts[4] == "exec"
    )
    if (
        not item.generated
        or not (
            direct_chat_output
            or direct_exec_output
            or (
                len(parts) >= 10
                and parts[:2] == ("outputs", "chat")
                and parts[3].startswith("turn_")
                and parts[4] == "exec"
                and parts[5] == "outputs"
                and parts[6] == "chat"
                and parts[8].startswith("turn_")
            )
        )
        or any(part in {".", ".."} for part in parts)
    ):
        raise WorkspaceError("Only generated chat tool outputs support file actions.")
    binding = service.binding_by_id(workspace_id)
    cursor = binding.root
    for part in parts:
        cursor /= part
        if cursor.is_symlink():
            raise WorkspaceError("Generated output paths cannot contain symbolic links.")
    path = service.resolve(binding, item.relative_path, write=True)
    if not path.is_file():
        raise WorkspaceError("The original generated file is unavailable.")
    return path, item


def inspect_chat_exec_output(
    service: ContentWorkspaceService, workspace_id: str, item_id: str
) -> dict:
    """Describe the workspace copy behind an immutable chat attachment."""
    path, item = _chat_exec_output(service, workspace_id, item_id)
    stat = path.stat()
    fingerprint = hashlib.sha256(
        f"{item.relative_path}\0{stat.st_size}\0{stat.st_mtime_ns}\0{stat.st_ino}".encode()
    ).hexdigest()
    return {"file_path": str(path), "file_bytes": stat.st_size, "fingerprint": fingerprint}


def remove_chat_exec_output(
    service: ContentWorkspaceService, workspace_id: str, item_id: str, fingerprint: str
) -> dict:
    """Remove one unchanged generated workspace copy, keeping its chat snapshot."""
    path, item = _chat_exec_output(service, workspace_id, item_id)
    preview = inspect_chat_exec_output(service, workspace_id, item_id)
    if preview["fingerprint"] != fingerprint:
        raise WorkspaceError("The generated file changed. Review its details again.")
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != item.sha256:
        raise WorkspaceError("The generated file differs from its chat attachment.")
    path.unlink()
    return {"removed": True, "file_bytes": preview["file_bytes"]}
