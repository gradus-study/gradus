# MIT-licensed project file (not derived from DeepTutor sources).
"""Casdoor-backed library access-list operations."""

from __future__ import annotations

from contextlib import contextmanager, nullcontext
import json
from pathlib import Path

from .account import Principal, current_principal, registered_users
from .casdoor_grants import RuntimeGrantWriter, _save_lock, _subject
from .casdoor_translation import Permission, encode
from .entry import Action, Resource, ResourceType, check


class UnsafeLibraryDeletion(RuntimeError):
    """A library deletion could not be checked safely against all registrations."""


def registered_slash_library_for_deletion(name: str):
    """Resolve an owned legacy slash name after checking its path and all parent registrations.

    Returns:
        The current manager and exact registered name, or None if the name is not owned.

    Raises:
        UnsafeLibraryDeletion: A path component is redirected or another catalog is unreadable.
    """
    from deeptutor.access.knowledge import current_kb_manager
    from deeptutor.multi_user import paths
    from deeptutor.services.file_io import shared_path_lock

    manager = current_kb_manager()
    try:
        config = manager._load_config()
        entries = config.get("knowledge_bases", {})
        if not isinstance(entries, dict) or not isinstance(entries.get(name), dict):
            return None
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        raise UnsafeLibraryDeletion from exc

    root = Path(manager.base_dir).absolute()
    real_root = root.resolve()
    target = root / name
    try:
        if not target.resolve().is_relative_to(real_root):
            return None
        candidate = root
        for component in name.split("/"):
            if not component or component in {".", ".."}:
                return None
            candidate = candidate / component
            if candidate.is_symlink():
                raise UnsafeLibraryDeletion
    except (OSError, ValueError, RuntimeError) as exc:
        raise UnsafeLibraryDeletion from exc

    prefixes = {"/".join(name.split("/")[:index]) for index in range(1, len(name.split("/")))}
    catalog_roots = [paths.ADMIN_WORKSPACE_ROOT / "knowledge_bases"]
    try:
        if paths.USERS_ROOT.is_dir():
            catalog_roots.extend(
                directory / "knowledge_bases"
                for directory in paths.USERS_ROOT.iterdir()
                if directory.is_dir() and not directory.is_symlink()
            )
    except OSError as exc:
        raise UnsafeLibraryDeletion from exc

    for catalog_root in catalog_roots:
        catalog = catalog_root / "kb_config.json"
        try:
            if not catalog.is_file():
                continue
            with shared_path_lock(catalog):
                stored = json.loads(catalog.read_text(encoding="utf-8"))
            registered = stored.get("knowledge_bases", {}) if isinstance(stored, dict) else None
            if not isinstance(registered, dict):
                raise UnsafeLibraryDeletion
        except UnsafeLibraryDeletion:
            raise
        except (OSError, ValueError, TypeError) as exc:
            raise UnsafeLibraryDeletion from exc
        if prefixes.intersection(registered):
            raise UnsafeLibraryDeletion
    return manager, name


def _policy_resource(library_id: str, principal: Principal) -> str:
    """Qualify a caller-relative library id with its owning account for Casdoor."""
    if library_id.startswith("account:kb:"):
        return f"account:{principal.user_id}:" + library_id[len("account:") :]
    if library_id.startswith("workspace:"):
        return f"account:{principal.user_id}:" + library_id
    return library_id


def storage_owner_id(library_id: str) -> str | None:
    """The account whose storage holds a library the caller already resolved.

    None for administrator libraries, which belong to no single account.
    """
    resource = _policy_resource(library_id, current_principal())
    return resource.split(":", 2)[1] if resource.startswith("account:") else None


def _authorized(kb_ref: str) -> tuple[str, Principal]:
    from deeptutor.access.knowledge import resolve_kb

    principal = current_principal()
    resolved = resolve_kb(kb_ref)
    resource = _policy_resource(resolved.id, principal)
    # Owner is evidence metadata. Storage-qualified ids retain ownership for
    # pre-existing libraries whose catalog has no explicit owner field.
    owner = resolved.metadata.get("owner_id")
    if owner is None and resource.startswith("account:"):
        owner = resource.split(":", 2)[1]
    if (
        owner != principal.user_id
        and not check(principal, Action.manage, Resource(ResourceType.system, "*")).allowed
    ):
        raise PermissionError("library access list requires owner or administrator")
    return resource, principal


def _writer() -> RuntimeGrantWriter:
    return RuntimeGrantWriter()


def require_library_owner(kb_ref: str) -> None:
    """Require the library owner or a Casdoor administrator."""
    _authorized(kb_ref)


@contextmanager
def library_lock(resource: str):
    """Serialize all policy and catalog changes for one logical library."""
    with _save_lock("library:" + resource, scope="library"):
        yield


@contextmanager
def library_registration(manager, name: str):
    """Clear policies from an earlier incarnation before registering a name."""
    from deeptutor.services.workspace.context import current_workspace_id
    from deeptutor.services.workspace.knowledge import qualified_kb_id

    from .knowledge import account_kb_manager, admin_kb_base_dir

    actor = current_principal()
    root = manager.base_dir.resolve()
    if root == admin_kb_base_dir().resolve():
        resource = "admin:kb:" + name
    else:
        # The manager decides the scope: account-level stores (such as subagent
        # connections) are registered outside the request's active workspace.
        account_level = root == account_kb_manager().base_dir.resolve()
        workspace = "" if account_level else current_workspace_id()
        resource = _policy_resource(qualified_kb_id(name, workspace), actor)
    with library_lock(resource):
        if name in manager.list_knowledge_bases():
            raise ValueError(f"Knowledge base '{name}' already exists")
        _delete_library_access_locked(resource, actor)
        yield


def _matching(row: dict, encoded: str, kind: str, target: str) -> bool:
    field = "groups" if kind == "group" else "users"
    member = target.removeprefix("group:")
    if encoded not in (row.get("resources") or []) or member not in (row.get(field) or []):
        return False
    if _is_publication(row, encoded):
        return False
    # Never remove a policy that also authorizes another library or subject.
    if (
        row.get("resources") != [encoded]
        or row.get(field) != [member]
        or row.get("roles")
        or row.get("users" if kind == "group" else "groups")
    ):
        raise ValueError("Cannot edit a policy shared with other resources or subjects")
    expected = Permission(target, encoded, tuple(row.get("actions") or ())).name
    return (
        row.get("name") in {expected, expected + "-library-access"}
        and str(row.get("effect") or "").lower() == "allow"
    )


def _is_publication(row: dict, encoded: str) -> bool:
    """Recognize the existing standard-users publication policy by its identity."""
    organization = str(row.get("owner") or "gradus")
    group = organization + "/standard-users"
    if (
        not encoded.startswith("knowledge_base:admin%3Akb%3A")
        or row.get("groups") != [group]
        or row.get("users")
        or row.get("roles")
        or row.get("resources") != [encoded]
        or set(row.get("actions") or ()) != {"read", "use"}
        or str(row.get("effect") or "").lower() != "allow"
    ):
        return False
    return row.get("name") == Permission("group:" + group, encoded, ("read", "use")).name


def _access_policy(value: dict) -> dict:
    """Give access-list rows a distinct identity from publication rows."""
    return value | {"name": value["name"] + "-library-access"}


def list_access(kb_ref: str) -> list[dict]:
    resource, _ = _authorized(kb_ref)
    writer = _writer()
    try:
        encoded = encode(ResourceType.knowledge_base, resource)
        rows = writer.permission_rows()
        accounts = {_subject(user.id): user.id for user in registered_users()}
        result = []
        for row in rows:
            if encoded not in (row.get("resources") or []):
                continue
            if str(row.get("effect") or "").lower() != "allow":
                continue
            if _is_publication(row, encoded):
                continue
            for user in row.get("users") or []:
                uid = accounts.get(user, user)
                result.append(
                    {
                        "kind": "user",
                        "id": uid,
                        "access": "write" if "write" in row.get("actions", []) else "read",
                    }
                )
            for group in row.get("groups") or []:
                result.append(
                    {
                        "kind": "group",
                        "id": group,
                        "access": "write" if "write" in row.get("actions", []) else "read",
                    }
                )
        return result
    finally:
        writer.close()


def grant_access(kb_ref: str, *, kind: str, subject: str, access: str) -> dict:
    resource, actor = _authorized(kb_ref)
    if kind not in {"user", "group"} or access not in {"read", "write"} or not subject:
        raise ValueError("kind, subject and access are invalid")
    target = "group:" + subject if kind == "group" else _subject(subject)
    actions = ("read", "use") if access == "read" else ("read", "use", "write")
    writer = _writer()
    try:
        # The account's lock too: the account may be in the middle of being deleted.
        account_lock = _save_lock(subject) if kind == "user" else nullcontext()
        with library_lock(resource), account_lock:
            if kind == "user":
                target = _subject(subject)
            resource, actor = _authorized(kb_ref)
            value = _access_policy(
                Permission(target, encode(ResourceType.knowledge_base, resource), actions).object()
            )
            for row in writer.permission_rows():
                if _matching(row, value["resources"][0], kind, target):
                    writer.delete_permission(row, actor=actor.user_id)
            writer.add_permission(value, actor=actor.user_id)
        return {"kind": kind, "id": subject, "access": access}
    finally:
        writer.close()


def _delete_library_access_locked(resource: str, actor: Principal) -> None:
    """Clear direct access policies while the caller holds ``library_lock``."""
    encoded = encode(ResourceType.knowledge_base, resource)
    writer = _writer()
    try:
        for row in writer.permission_rows():
            if (
                row.get("resources") == [encoded]
                and (
                    str(row.get("name") or "").endswith("-library-access")
                    or (not row.get("roles") and (row.get("users") or row.get("groups")))
                )
                and not _is_publication(row, encoded)
            ):
                writer.delete_permission(row, actor=actor.user_id)
    finally:
        writer.close()


@contextmanager
def deleting_library(kb_ref: str):
    """Hold a library's lock while the caller deletes it; yield the access-list clearer.

    Ownership is checked again under the lock, and the lock covers the local
    deletion, so a grant that passed its check earlier either lands before the
    access list is cleared or finds the library gone. The caller clears
    the access list just before deleting, so a failure earlier keeps it intact.
    """
    resource, _ = _authorized(kb_ref)
    with library_lock(resource):
        resource, actor = _authorized(kb_ref)
        yield lambda: _delete_library_access_locked(resource, actor)


@contextmanager
def deleting_registered_slash_library(manager, name: str):
    """Lock and clear access for a slash name already verified in the caller's catalog."""
    from deeptutor.access.knowledge import admin_kb_base_dir, current_kb_manager
    from deeptutor.services.workspace.context import current_workspace_id
    from deeptutor.services.workspace.knowledge import qualified_kb_id

    actor = current_principal()
    if manager is not current_kb_manager():
        raise PermissionError("library is outside the current account")
    manager.config = manager._load_config()
    if not isinstance(manager.config.get("knowledge_bases", {}).get(name), dict):
        raise PermissionError("library is outside the current account")
    root = manager.base_dir.resolve()
    if not (root / name).resolve().is_relative_to(root):
        raise PermissionError("library is outside the current account")
    if root == admin_kb_base_dir().resolve():
        resource = "admin:kb:" + name
    else:
        resource = _policy_resource(qualified_kb_id(name, current_workspace_id()), actor)
    with library_lock(resource):
        yield lambda: _delete_library_access_locked(resource, actor)


def revoke_access(kb_ref: str, *, kind: str, subject: str) -> None:
    resource, actor = _authorized(kb_ref)
    if kind not in {"user", "group"} or not subject:
        raise ValueError("kind and subject are invalid")
    target = "group:" + subject if kind == "group" else _subject(subject)
    writer = _writer()
    try:
        with library_lock(resource):
            resource, actor = _authorized(kb_ref)
            encoded = encode(ResourceType.knowledge_base, resource)
            for row in writer.permission_rows():
                if _matching(row, encoded, kind, target):
                    writer.delete_permission(row, actor=actor.user_id)
    finally:
        writer.close()
