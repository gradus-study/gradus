# Modified by the Gradus project, 2026.
"""Stable references to knowledge catalogs without copying existing indexes."""

from __future__ import annotations

from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import replace
import json
from pathlib import Path
import sqlite3

from deeptutor.core.errors import AccessError
from deeptutor.services.path_service import PathService

library_request: ContextVar[bool] = ContextVar("knowledge_library_request", default=False)
# The workspace whose library page made a library request. Library requests
# run unscoped so qualified ids resolve into any store, but the page lists only
# the knowledge bases stored in the workspace it is opened in.
library_viewer: ContextVar[str | None] = ContextVar("knowledge_library_viewer", default=None)


def qualified_kb_id(name: str, workspace_id: str = "") -> str:
    return f"workspace:{workspace_id}:kb:{name}" if workspace_id else f"account:kb:{name}"


def knowledge_metadata_candidates(account: PathService, owner_id: str) -> list[dict]:
    """Enumerate an owner's account and workspace KB metadata without grants."""
    from deeptutor.knowledge.manager import KnowledgeBaseManager
    from deeptutor.services.workspace.context import WorkspacePathService, WorkspaceScope

    scopes = [("", account)]
    catalog = account.get_runtime_state_dir() / "workspaces.sqlite3"
    if not catalog.resolve().is_relative_to(account.workspace_root.resolve()):
        raise ValueError("Workspace catalog escapes its account")
    if catalog.exists():
        with closing(sqlite3.connect(f"{catalog.as_uri()}?mode=ro", uri=True)) as conn:
            bindings = [json.loads(row[0]) for row in conn.execute(
                "SELECT payload FROM workspaces ORDER BY rowid"
            )]
        for binding in bindings:
            if (
                binding["owner_id"] != owner_id
                or binding["kind"] != "workspace"
                or binding.get("archived")
            ):
                continue
            root = Path(binding["path"]).resolve()
            if not root.is_dir():
                raise OSError("Workspace directory unavailable")
            workspace_id = binding["workspace_id"]
            scope = WorkspaceScope(workspace_id, account.workspace_root, root)
            scopes.append((workspace_id, WorkspacePathService(account, scope)))
    for _, service in scopes:
        if not service.get_knowledge_bases_root().resolve().is_relative_to(
            service.workspace_root.resolve()
        ):
            raise ValueError("Knowledge catalog escapes its scope")
    return [
        {
            "id": qualified_kb_id(name, workspace_id),
            "name": name,
            "workspace_id": workspace_id,
        }
        for workspace_id, service in scopes
        for name in KnowledgeBaseManager.metadata_candidates(
            service.get_knowledge_bases_root()
        )
    ]


def library_roots(account: PathService, owner_id: str) -> dict[str, Path]:
    """Where each workspace of an account keeps libraries, archived ones too; "" is the account.

    The places are as registered: if one has since become a link, ``resolve()`` leads elsewhere.
    """
    from deeptutor.services.workspace.context import WorkspacePathService, WorkspaceScope

    roots = {"": account.get_knowledge_bases_root()}
    catalog = account.get_runtime_state_dir() / "workspaces.sqlite3"
    if not catalog.exists():
        return roots
    with closing(sqlite3.connect(f"{catalog.absolute().as_uri()}?mode=ro", uri=True)) as conn:
        rows = [json.loads(row[0]) for row in conn.execute("SELECT payload FROM workspaces")]
    for row in rows:
        if row["owner_id"] == owner_id and row["kind"] == "workspace":
            registered = Path(row["path"])
            content = registered.resolve()
            scope = WorkspaceScope(row["workspace_id"], account.workspace_root, content)
            libraries = WorkspacePathService(account, scope).get_knowledge_bases_root()
            roots[row["workspace_id"]] = registered / libraries.relative_to(content)
    return roots


def workspace_id_for_kb_base_dir(base_dir: str | Path) -> str | None:
    """Find the owned storage scope for a KB directory used by a background job."""
    from deeptutor.multi_user.paths import get_account_path_service
    from deeptutor.services.path_service import get_path_service
    from deeptutor.services.workspace import get_content_workspace_service
    from deeptutor.services.workspace.context import workspace_context
    from deeptutor.services.workspace.models import WorkspaceError

    root = Path(base_dir).resolve()
    if root == get_account_path_service().get_knowledge_bases_root().resolve():
        return ""
    for row in get_content_workspace_service()._catalog():
        if row.get("kind") != "workspace":
            continue
        try:
            with workspace_context(row["workspace_id"]):
                if root == get_path_service().get_knowledge_bases_root().resolve():
                    return str(row["workspace_id"])
        except WorkspaceError:
            # A refused folder holds none of this account's libraries.
            continue
    return None


def parse_kb_id(value: str) -> tuple[str, str] | None:
    if value.startswith("account:kb:"):
        return "", value[len("account:kb:") :]
    if value.startswith("workspace:"):
        prefix, separator, name = value.partition(":kb:")
        if separator and prefix[len("workspace:") :]:
            return prefix[len("workspace:") :], name
        raise AccessError(status_code=404, detail="Invalid knowledge resource reference")
    return None


def _move_aliases_path():
    from deeptutor.multi_user.paths import get_account_path_service

    return get_account_path_service().get_runtime_state_dir() / "knowledge-move-aliases.json"


def move_aliases() -> dict[str, str]:
    """Old qualified IDs remain valid in saved sessions and learning sources."""
    path = _move_aliases_path()
    if not path.exists():
        return {}
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("Knowledge move aliases are damaged.")
    return {str(key): str(target) for key, target in value.items()}


def canonical_kb_id(value: str) -> str:
    aliases = move_aliases()
    seen = set()
    while value in aliases:
        if value in seen:
            raise ValueError("Knowledge move aliases contain a cycle.")
        seen.add(value)
        value = aliases[value]
    return value


def resolve_qualified(kb_ref: str, *, require_write=False):
    from deeptutor.access.knowledge import resolve_kb_in_scope as _resolve_kb
    from deeptutor.services.workspace.context import workspace_context

    kb_ref = canonical_kb_id(kb_ref)
    parsed = parse_kb_id(kb_ref)
    if parsed is None:
        return _resolve_kb(kb_ref, require_write=require_write)
    workspace_id, name = parsed
    # Catalog lookup validates the current account's ownership. Do not accept
    # filesystem paths or switch authenticated users based on a reference.
    try:
        from deeptutor.services.workspace.models import WorkspaceError

        token = library_request.set(False)
        try:
            with workspace_context(workspace_id) as scope:
                if require_write and scope.archived:
                    raise WorkspaceError("Restore this workspace before changing its resources.")
                # Explicit own prefix prevents fallback to a granted admin KB.
                resource = _resolve_kb(f"user:kb:{name}", require_write=require_write)
        finally:
            library_request.reset(token)
    except WorkspaceError as exc:
        raise AccessError(
            status_code=404, detail="Knowledge resource workspace is unavailable"
        ) from exc
    return replace(resource, id=kb_ref)


def knowledge_catalog() -> list[dict]:
    from deeptutor.access.knowledge import (
        list_knowledge_bases_in_scope as _list_visible_knowledge_bases,
    )
    from deeptutor.services.workspace import get_content_workspace_service
    from deeptutor.services.workspace.context import workspace_context

    rows = [{"workspace_id": "", "display_name": "Account library", "kind": "general"}]
    rows += [
        r
        for r in get_content_workspace_service()._catalog()
        if r["kind"] == "workspace" and not r.get("archived")
    ]
    items, seen = [], set()
    token = library_request.set(False)
    try:
        for row in rows:
            # One missing folder must not hide the rest of the resource library.
            from deeptutor.services.workspace.models import WorkspaceError

            try:
                with workspace_context(row["workspace_id"]):
                    entries = _list_visible_knowledge_bases()
            except (WorkspaceError, OSError):
                continue
            for entry in entries:
                rid = (
                    entry["id"]
                    if entry.get("assigned")
                    else qualified_kb_id(entry["name"], row["workspace_id"])
                )
                if rid in seen:
                    continue
                seen.add(rid)
                items.append(
                    {
                        **entry,
                        "id": rid,
                        "workspace_id": row["workspace_id"],
                        "provenance_label": entry.get("provenance_label")
                        if entry.get("assigned")
                        else row["display_name"],
                    }
                )
    finally:
        library_request.reset(token)
    return items


def knowledge_catalog_names() -> list[str]:
    """Return visible library names without building the catalog's display rows."""
    from deeptutor.access.knowledge import (
        list_knowledge_bases_in_scope as _list_visible_knowledge_bases,
    )
    from deeptutor.services.workspace import get_content_workspace_service
    from deeptutor.services.workspace.context import workspace_context
    from deeptutor.services.workspace.models import WorkspaceError

    rows = [{"workspace_id": ""}]
    rows += [
        {"workspace_id": r["workspace_id"]}
        for r in get_content_workspace_service()._catalog()
        if r["kind"] == "workspace" and not r.get("archived")
    ]
    libraries: dict[str, str] = {}
    token = library_request.set(False)
    try:
        for row in rows:
            try:
                with workspace_context(row["workspace_id"]):
                    for item in _list_visible_knowledge_bases():
                        resource_id = (
                            item["id"]
                            if item.get("assigned")
                            else qualified_kb_id(item["name"], row["workspace_id"])
                        )
                        libraries.setdefault(resource_id, item["name"])
            except (WorkspaceError, OSError):
                continue
    finally:
        library_request.reset(token)
    return list(libraries.values())


def resolve_selected(kb_ref: str, selected: list[str], *, require_write=False):
    from deeptutor.access.knowledge import (
        DEFAULT_KB_ALIASES,
    )
    from deeptutor.access.knowledge import (
        split_kb_reference as _strip_resource_prefix,
    )

    selected = list(dict.fromkeys(canonical_kb_id(ref) for ref in selected))
    kb_ref = canonical_kb_id(kb_ref)
    source, name = _strip_resource_prefix(kb_ref)
    if kb_ref in selected:
        return resolve_qualified(kb_ref, require_write=require_write)
    # Old conversations store bare names. Preserve these only if the selection
    # identifies one unambiguous resource; never guess between same-name KBs.
    matches = [
        rid for rid in selected if (parse_kb_id(rid) or _strip_resource_prefix(rid))[1] == name
    ]
    # A library may itself be called "default". While it is not selected, its name must not
    # open the first selected one.
    if (
        not matches
        and source is None
        and name.lower() in DEFAULT_KB_ALIASES
        and name.lower() not in {library_name.lower() for library_name in knowledge_catalog_names()}
    ):
        matches = selected[:1]
    if len(matches) == 1 and parse_kb_id(kb_ref) is None and not kb_ref.startswith("admin:kb:"):
        return resolve_qualified(matches[0], require_write=require_write)
    raise AccessError(status_code=403, detail="Knowledge base is not assigned to this workspace")


# Explicit learning-source choices add read access within the current account;
# they never grant writes or change the workspace receiving generated content.
learning_source_kbs: ContextVar[frozenset[str]] = ContextVar(
    "learning_source_kbs", default=frozenset()
)


@contextmanager
def learning_source_access(refs):
    chosen = frozenset(str(ref) for ref in refs if ref)
    token = learning_source_kbs.set(learning_source_kbs.get() | chosen)
    try:
        yield
    finally:
        learning_source_kbs.reset(token)
