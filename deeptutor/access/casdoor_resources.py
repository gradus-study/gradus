"""Owner metadata plans; unresolved owner dependencies never become policy allows."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
from urllib.parse import unquote

from .casdoor_client import Denied
from .casdoor_translation import encode
from .entry import Action, Resource, ResourceType

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class OwnerPlan:
    canonical_id: str
    available: bool = True
    owned: bool = False
    allowed: bool = True
    selections: tuple[str, ...] | None = None
    audit: object = None
    value: object = None
    admin_required: bool = False
    shared_admin_library: bool = False
    granted_library: bool = False


def child(root, name):
    """Reject traversal and redirected storage before reading owner metadata."""
    if not isinstance(name, str) or not name or name in {".", ".."} or "/" in name or "\\" in name:
        raise Denied("resource_id")
    path = root / name
    if not path.resolve().is_relative_to(root.resolve()):
        raise Denied("owner_scope")
    return path


def contained(root, path):
    if not path.resolve().is_relative_to(root.resolve()):
        raise Denied("owner_scope")
    return path


def admin_library_visibility(root: Path, names) -> dict[str, bool]:
    """Whether a Casdoor library allow may stand without an explicit assignment.

    Read fresh under the catalog lock, after Casdoor allowed the request, so a
    publication grant that outlived a hide (an orphan) never exposes a library
    hidden on disk. A book library is True only with an explicit
    ``visible_to_students: true`` (publication writes it); a missing flag, a
    hidden library or a name without an entry is False, unlike legacy's
    missing-means-visible. A connected library is always False: as in legacy it
    is never part of the default student set, so only an explicit assignment
    reaches it, even if a publication grant for the same name survived.
    """
    from deeptutor.knowledge.kb_types import is_default_shared_library
    from deeptutor.services.file_io import shared_path_lock

    config_file = child(root, "kb_config.json")
    with shared_path_lock(config_file):
        try:
            config = json.loads(config_file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            config = {"knowledge_bases": {}}
        except (OSError, ValueError) as exc:
            raise Denied("owner_catalog") from exc
    entries = config.get("knowledge_bases") if isinstance(config, dict) else None
    if not isinstance(entries, dict):
        raise Denied("owner_catalog")
    return {
        name: isinstance(entries.get(name), dict)
        and is_default_shared_library(entries[name])
        and entries[name].get("visible_to_students") is True
        for name in names
    }


def owner_paths(principal, administrative=False, account_only=False):
    from deeptutor.multi_user import paths
    from deeptutor.multi_user.models import LOCAL_ADMIN_ID
    from deeptutor.services.path_service import PathService
    from deeptutor.services.workspace.context import WorkspacePathService, get_workspace_scope

    root = (
        paths.ADMIN_WORKSPACE_ROOT if administrative else child(paths.USERS_ROOT, principal.user_id)
    )
    contained(root, root / "user")
    contained(root, root / "user" / "workspace")
    contained(root, root / "user" / ".runtime")
    contained(root, root / "user" / "settings")
    account = PathService(workspace_root=root)
    scope = get_workspace_scope()
    if account_only or scope is None or not scope.workspace_id:
        return account, ""
    if scope.account_root != root.resolve() or scope.archived:
        raise Denied("owner_scope")
    # The installed scope came from the workspace owner. Revalidate it from its
    # read-only catalog rather than a service that infers scope from local role.
    from contextlib import closing
    import sqlite3

    catalog = account.get_runtime_state_dir() / "workspaces.sqlite3"
    with closing(sqlite3.connect(f"{catalog.as_uri()}?mode=ro", uri=True)) as conn:
        rows = [json.loads(row[0]) for row in conn.execute("SELECT payload FROM workspaces")]
    if not any(
        row.get("workspace_id") == scope.workspace_id
        and row.get("owner_id") == (LOCAL_ADMIN_ID if administrative else principal.user_id)
        and row.get("kind") == "workspace"
        and not row.get("archived")
        and Path(row["path"]).resolve() == scope.content_root.resolve()
        for row in rows
    ):
        raise Denied("owner_scope")
    return WorkspacePathService(account, scope), scope.workspace_id


def qualify(principal, kind, name, workspace=""):
    scope = f"workspace:{workspace}:" if workspace else ""
    return f"account:{principal.user_id}:{scope}{kind}:{name}"


def library_owner(encoded):
    """The one account whose libraries a permission's resource names; None if there is no such one.

    The reverse of ``encode`` and ``qualify``. The policy model matches with keyMatch: what follows
    the first ``*`` does not count, and what stands before it may cover the libraries of many.
    Raises ValueError unless the rest is written exactly as those two write it, for the owner would
    then be a guess.
    """
    if not isinstance(encoded, str):
        raise ValueError("Unreadable permission resource")
    prefix = ResourceType.knowledge_base.value + ":"
    stem, wildcard, _ = encoded.partition("*")
    if not stem.startswith(prefix):
        if wildcard or ":" in stem:
            return None
        raise ValueError("Unreadable permission resource")
    library_id = unquote(stem.removeprefix(prefix))
    if encode(ResourceType.knowledge_base, library_id) != stem:
        raise ValueError("Unreadable permission resource")
    if not library_id.startswith("account:"):
        return None
    scope, separator, name = library_id.removeprefix("account:").partition(":kb:")
    owner, workspace, _ = scope.partition(":workspace:")
    if wildcard:
        return owner if owner and (separator or workspace) else None
    if not (separator and name and owner):
        raise ValueError("Unreadable permission resource")
    return owner


def administrative_scope():
    """An installed storage scope is metadata, never evidence of authority."""
    from deeptutor.multi_user import paths
    from deeptutor.services.workspace.context import get_workspace_scope

    scope = get_workspace_scope()
    return (
        scope is not None and scope.account_root.resolve() == paths.ADMIN_WORKSPACE_ROOT.resolve()
    )


def storage_owner(principal, administrative):
    from deeptutor.multi_user.models import LOCAL_ADMIN_ID

    from .account import Principal

    return Principal(LOCAL_ADMIN_ID, "") if administrative else principal


def _audit(principal, resource):
    from deeptutor.multi_user.audit import _write

    _write(
        {
            "time": datetime.now(timezone.utc).isoformat(),
            "actor_id": principal.user_id,
            "resource_type": resource.type.value,
            "resource_id": resource.id,
            "action": "read" if resource.type is ResourceType.session else "rag_query",
        }
    )


def _usable_paths(root: Path, entry: dict) -> dict:
    """The library record without external paths its account may not use.

    The library itself still resolves, so its owner can disconnect it, but the
    vault tools never receive a refused path.
    """
    linked_paths = ("external_path", "vault_path", "db_path", "server_url")
    if not any(entry.get(key) for key in linked_paths):
        return entry
    from deeptutor.services.rag.linked_kb import stored_path_allowed

    refused = {
        key for key in linked_paths if entry.get(key) and not stored_path_allowed(root, entry[key])
    }
    return {key: value for key, value in entry.items() if key not in refused}


def knowledge(principal, action, resource, administrative=False):
    from deeptutor.knowledge.kb_types import is_connected_kb
    from deeptutor.multi_user import paths
    from deeptutor.multi_user.models import KnowledgeResource

    from .knowledge import DEFAULT_KB_ALIASES

    if action not in {Action.read, Action.use, Action.write}:
        raise Denied("unsupported_request")
    own, workspace = owner_paths(principal, administrative)
    rid = resource.id
    owner = storage_owner(principal, administrative)
    foreign = False
    if rid.startswith("account:") and ":kb:" in rid and not rid.startswith("account:kb:"):
        account_id, name = rid[len("account:") :].split(":kb:", 1)
        if account_id != owner.user_id:
            from deeptutor.services.path_service import PathService

            from .account import Principal, Unauthenticated, resolve_user

            # A qualified resource can select storage, never the acting identity.
            try:
                known = ":" not in account_id and resolve_user(account_id) is not None
            except Unauthenticated:
                known = False
            if not known:
                raise Denied("owner_scope")
            own = PathService(workspace_root=child(paths.USERS_ROOT, account_id))
            workspace = ""
            owner = Principal(account_id, "")
            foreign = True
    source = None
    for prefix, label in (("admin:kb:", "admin"), ("user:kb:", "user"), ("account:kb:", "user")):
        if rid.startswith(prefix):
            source, rid = label, rid[len(prefix) :]
            break
    own_prefix = qualify(owner, "kb", "", workspace)
    if rid.startswith(own_prefix):
        source, rid = "user", rid[len(own_prefix) :]
    if rid.startswith("workspace:"):
        prefix = f"workspace:{workspace}:kb:"
        if not workspace or not rid.startswith(prefix):
            raise Denied("owner_scope")
        source, rid = "user", rid[len(prefix) :]
    own_root = own.get_knowledge_bases_root()
    contained(own.workspace_root, own_root)
    admin_root = paths.ADMIN_WORKSPACE_ROOT / "knowledge_bases"
    for label, root in (("user", own_root), ("admin", admin_root)):
        if source and label != source:
            continue
        if not root.is_dir():
            continue
        file = child(root, "kb_config.json")
        if not file.is_file():
            continue
        try:
            config = json.loads(file.read_text(encoding="utf-8"))
            if not isinstance(config, dict) or not isinstance(config.get("knowledge_bases"), dict):
                raise Denied("owner_catalog")
        except (OSError, ValueError, Denied):
            if label == "user":
                continue
            raise
        entries = config["knowledge_bases"]
        name = rid
        directory = child(root, name)
        # An id names one library, and a library may itself be called "default". Only a bare
        # word that no library bears stands for the default one.
        if (
            source is None
            and rid.lower() in DEFAULT_KB_ALIASES
            and rid.lower() not in {key.lower() for key in entries}
            and entries
        ):
            available = {}
            for key, entry in entries.items():
                key_path = child(root, key)
                if not isinstance(entry, dict):
                    raise Denied("owner_catalog")
                if is_connected_kb(entry) or key_path.is_dir():
                    available[key] = entry
            if available:
                default = config.get("defaults", {}).get("default_kb")
                name = default if default in available else sorted(available)[0]
                directory = child(root, name)
        library = entries.get(name)
        if not isinstance(library, dict):
            continue
        if not is_connected_kb(library) and not directory.is_dir():
            continue
        canonical = qualify(owner, "kb", name, workspace) if label == "user" else f"admin:kb:{name}"
        if administrative and label == "user" and not workspace and not foreign:
            canonical = f"admin:kb:{name}"
        value = KnowledgeResource(
            id=canonical,
            name=name,
            base_dir=root,
            source=label,
            assigned=label == "admin" or foreign,
            read_only=label == "admin" or foreign,
            metadata=_usable_paths(root, library),
        )
        return OwnerPlan(
            canonical,
            owned=label == "user" and not foreign,
            admin_required=label == "admin" and action is Action.write,
            audit=_audit if label == "admin" and action is Action.use else None,
            value=value,
            shared_admin_library=label == "admin",
            granted_library=foreign,
        )
    raise Denied("owner_unavailable")


@dataclass(frozen=True)
class GrantedLibrary:
    """Another account's library that its access list opens to the caller."""

    id: str
    name: str
    writable: bool


@dataclass(frozen=True)
class KnowledgeScope:
    """The caller's KB storage root and the other libraries Casdoor lets it read."""

    root: Path
    administrative: bool
    shared: tuple[str, ...]
    granted: tuple[GrantedLibrary, ...] = ()
    shared_unreadable: bool = False


def granted_library_names(principal, resources, administrative=False):
    """Map the ids of existing libraries of other accounts among *resources* to their names.

    A library that is gone, or whose account is, cannot be opened and is left out.
    """
    prefix = ResourceType.knowledge_base.value + ":"
    names = {}
    for encoded in sorted(resources):
        library_id = unquote(encoded.removeprefix(prefix))
        if not encoded.startswith(prefix) or library_id.startswith(f"account:{principal.user_id}:"):
            continue
        try:
            plan = knowledge(
                principal,
                Action.read,
                Resource(ResourceType.knowledge_base, library_id),
                administrative,
            )
        except (Denied, OSError, ValueError):
            continue
        if plan.granted_library and plan.canonical_id == library_id:
            names[library_id] = plan.value.name
    return names


def knowledge_scope_candidates(principal, administrative=False):
    """Return the caller's KB root and shared-library candidate names, without grants.

    Administrators list the shared catalog as their own storage, so they have no
    separate shared candidates, as in the legacy listing.
    """
    from deeptutor.knowledge.manager import KnowledgeBaseManager
    from deeptutor.multi_user import paths

    own, _ = owner_paths(principal, administrative)
    root = contained(own.workspace_root, own.get_knowledge_bases_root())
    if administrative:
        return root, (), False
    shared_root = contained(
        paths.ADMIN_WORKSPACE_ROOT, paths.ADMIN_WORKSPACE_ROOT / "knowledge_bases"
    )
    try:
        shared = KnowledgeBaseManager.metadata_candidates(shared_root)
    except (OSError, ValueError) as exc:
        logger.warning("Shared knowledge catalog is unavailable: %s", type(exc).__name__)
        return root, (), True
    return root, tuple(sorted(shared)), False


def model_rows(principal, administrative=False):
    from deeptutor.multi_user import paths
    from deeptutor.multi_user.personal_models import personal_llm_rows
    from deeptutor.services.config.model_catalog import ModelCatalogService
    from deeptutor.services.config.provider_links import resolve_profile_provider

    from .models import is_owner_bound

    own, _ = owner_paths(principal, administrative)
    rows = []
    for source, root in (("personal", own.workspace_root), ("admin", paths.ADMIN_WORKSPACE_ROOT)):
        # Settings and credentials remain account-local in content workspaces.
        path = (
            own.get_settings_dir() if source == "personal" else root / "user" / "settings"
        ) / "model_catalog.json"
        boundary = (
            (
                paths.ADMIN_WORKSPACE_ROOT
                if administrative
                else child(paths.USERS_ROOT, principal.user_id)
            )
            if source == "personal"
            else root
        )
        contained(boundary, path)
        if not path.exists():
            continue
        catalog = ModelCatalogService(path=path).read_metadata()
        service = catalog.get("services", {}).get("llm", {})
        for profile in service.get("profiles", []):
            for model in profile.get("models", []):
                effective = resolve_profile_provider(catalog, "llm", profile, model)
                raw_bindings = (
                    profile.get("binding"),
                    profile.get("provider"),
                    effective.get("binding"),
                    effective.get("provider"),
                )
                if any(str(b or "").strip() not in {"", "custom"} for b in raw_bindings):
                    continue
                bound = is_owner_bound(profile) or is_owner_bound(effective)
                if source == "personal" and (administrative or not bound):
                    continue
                pid, mid = profile["id"], model["id"]
                canonical = (
                    qualify(principal, "model", pid + "/" + mid)
                    if source == "personal"
                    else f"admin:model:{pid}/{mid}"
                )
                if source == "personal":
                    # Reuse the owner's credential-free public row projection.
                    personal = personal_llm_rows(profiles=[{**profile, "models": [model]}])[0]
                    rows.append(
                        {
                            **personal,
                            "canonical_id": canonical,
                            "profile_name": profile.get("name") or pid,
                            "admin_required": False,
                            "is_active_default": False,
                        }
                    )
                    continue
                rows.append(
                    {
                        "canonical_id": canonical,
                        "profile_id": pid,
                        "model_id": mid,
                        "name": model.get("name") or mid,
                        "profile_name": profile.get("name") or pid,
                        "model": model.get("model") or "",
                        "provider": effective.get("binding") or "",
                        "source": source,
                        "available": True,
                        "admin_required": source == "admin" and bound,
                        "is_active_default": (
                            pid == service.get("active_profile_id")
                            and mid == service.get("active_model_id")
                        ),
                        "reasoning_effort": model.get("reasoning_effort"),
                        **{
                            f"declared_{key}": value
                            for key, value in model.get("capabilities", {}).items()
                            if key in {"reasoning", "vision"} and type(value) is bool
                        },
                    }
                )
    return rows


def model(principal, action, resource, administrative=False):
    if action is not Action.use:
        raise Denied("unsupported_request")
    rows = model_rows(principal, administrative)
    if resource.id == "llm":
        if any(row["source"] == "personal" for row in rows):
            return OwnerPlan("llm", owned=True)
        return OwnerPlan(
            "llm",
            selections=tuple(row["canonical_id"] for row in rows if not row["admin_required"]),
        )
    for row in rows:
        if resource.id == row["canonical_id"]:
            return OwnerPlan(
                resource.id,
                owned=row["source"] == "personal",
                value=row,
                admin_required=row["admin_required"],
            )
    raise Denied("owner_unavailable")


def file_resource(principal, action, resource, administrative=False):
    from deeptutor.multi_user import paths

    if action not in {Action.read, Action.use, Action.write}:
        raise Denied("unsupported_request")
    own, workspace = owner_paths(principal, administrative)
    kind = resource.type.value
    name = resource.id
    owner = storage_owner(principal, administrative)
    prefix = qualify(owner, kind, "", workspace if kind == "skill" else "")
    if name.startswith(prefix):
        name = name[len(prefix) :]
    shared = name.startswith(f"admin:{kind}:")
    builtin = name.startswith(f"builtin:{kind}:")
    if shared:
        name = name[len(f"admin:{kind}:") :]
    elif builtin:
        name = name[len(f"builtin:{kind}:") :]
    feature = "skills" if kind == "skill" else "personas"
    filename = "SKILL.md" if kind == "skill" else "PERSONA.md"
    own_root = own.get_workspace_dir() / feature
    if kind == "persona" and workspace:
        own_root = own.account.get_workspace_dir() / feature
    contained(
        (
            paths.ADMIN_WORKSPACE_ROOT
            if administrative
            else child(paths.USERS_ROOT, principal.user_id)
        )
        if kind == "persona"
        else own.workspace_root,
        own_root,
    )
    sources = [
        ("user", own_root),
        ("admin", paths.ADMIN_WORKSPACE_ROOT / "user" / "workspace" / feature),
    ]
    if kind == "skill":
        from deeptutor.services.skill.service import BUILTIN_SKILLS_ROOT

        sources.append(("builtin", BUILTIN_SKILLS_ROOT))
    for source, root in sources:
        if (shared and source != "admin") or (builtin and source != "builtin"):
            continue
        directory = child(root, name)
        file = child(directory, filename)
        if not file.is_file():
            continue
        canonical = (
            qualify(owner, kind, name, workspace if kind == "skill" else "")
            if source == "user"
            else f"{source}:{kind}:{name}"
        )
        return OwnerPlan(
            canonical,
            owned=source in {"user", "builtin"},
            allowed=action is not Action.write or source != "builtin",
            admin_required=action is Action.write and source == "admin",
        )
    raise Denied("owner_unavailable")


def session(principal, action, resource, administrative=False):
    from deeptutor.multi_user import paths
    from deeptutor.services.path_service import PathService
    from deeptutor.services.session.sqlite_reader import SQLiteSessionReader

    from .account import Principal

    if action not in {Action.read, Action.write, Action.use}:
        raise Denied("unsupported_request")
    owner = principal
    rid = resource.id
    requested_workspace = None
    if rid.startswith("account:"):
        parts = rid.split(":session:", 1)
        if len(parts) != 2:
            raise Denied("owner_scope")
        scope = parts[0][8:].split(":workspace:", 1)
        if ":" in scope[0]:
            raise Denied("owner_scope")
        owner = Principal(scope[0], "")
        requested_workspace = scope[1] if len(scope) == 2 else ""
        rid = parts[1]
    if owner.user_id == principal.user_id:
        service, workspace = owner_paths(principal, administrative)
        canonical_owner = storage_owner(owner, administrative)
    else:
        service = PathService(workspace_root=child(paths.USERS_ROOT, owner.user_id))
        workspace = ""
        canonical_owner = owner
    if requested_workspace is not None and requested_workspace != workspace:
        raise Denied("owner_scope")
    contained(service.workspace_root, service.get_chat_history_db())
    metadata = SQLiteSessionReader(service.get_chat_history_db()).get_session(rid)
    if not metadata or metadata.get("deleted_at") is not None:
        raise Denied("owner_unavailable")
    canonical = qualify(canonical_owner, "session", rid, workspace)
    return OwnerPlan(
        canonical,
        owned=owner == principal or owner.user_id == principal.user_id,
        allowed=owner.user_id == principal.user_id or action is Action.read,
        audit=_audit if owner.user_id != principal.user_id else None,
        admin_required=owner.user_id != principal.user_id,
    )


def mcp(principal, action, resource, administrative=False):
    from deeptutor.services.mcp.manager import SHARED_OWNER, get_mcp_manager

    if action is not Action.use:
        raise Denied("unsupported_request")
    if principal.user_id == SHARED_OWNER:
        raise Denied("owner_scope")
    manager = get_mcp_manager()
    for owner in (principal.user_id, SHARED_OWNER):
        for adapter in manager.adapters_for(owner):
            name = adapter.get_definition().name
            canonical = f"{owner}:{name}"
            if resource.id in {name, canonical}:
                return OwnerPlan(canonical, owned=owner == principal.user_id)
    raise Denied("owner_unavailable")


def listing_candidates(principal, kind, administrative=False):
    """Return (public id, policy id, owned) metadata without reading grants."""
    from deeptutor.multi_user import paths

    if kind is ResourceType.knowledge_base:
        from deeptutor.knowledge.manager import KnowledgeBaseManager
        from deeptutor.multi_user.models import LOCAL_ADMIN_ID
        from deeptutor.services.workspace.knowledge import (
            knowledge_metadata_candidates,
            qualified_kb_id,
        )

        rows = []
        owner_paths(principal, administrative)
        account, _ = owner_paths(principal, administrative, account_only=True)
        owner_id = LOCAL_ADMIN_ID if administrative else principal.user_id
        metadata = knowledge_metadata_candidates(account, owner_id)
        for item in metadata:
            workspace_id = item["workspace_id"]
            name = item["name"]
            if administrative and not workspace_id:
                public_id = f"admin:kb:{name}"
                policy_id = public_id
            else:
                public_id = qualified_kb_id(name, workspace_id)
                policy_id = qualify(
                    storage_owner(principal, administrative), "kb", name, workspace_id
                )
            rows.append((public_id, policy_id, True))
        if not administrative:
            admin_metadata = KnowledgeBaseManager.metadata_candidates(
                contained(
                    paths.ADMIN_WORKSPACE_ROOT, paths.ADMIN_WORKSPACE_ROOT / "knowledge_bases"
                )
            )
            for name in admin_metadata:
                rows.append((f"admin:kb:{name}", f"admin:kb:{name}", False))
        return rows

    if kind is ResourceType.model:
        return [
            (
                row["canonical_id"],
                row["canonical_id"],
                row["source"] == "personal" or administrative,
            )
            for row in model_rows(principal, administrative)
            if not row["admin_required"] or administrative
        ]

    if kind is ResourceType.skill:
        from deeptutor.services.skill.runtime import skill_metadata_sources

        own, workspace_id = owner_paths(principal, administrative)
        account, _ = owner_paths(principal, administrative, account_only=True)
        account_root = account.get_workspace_dir()
        # Workspace skill manifests live at the selected content root, not in
        # its private application-data tree.
        workspace_root = own.scope.content_root if workspace_id else None
        contained(account.workspace_root, account_root / "skills")
        contained(
            paths.ADMIN_WORKSPACE_ROOT, paths.ADMIN_WORKSPACE_ROOT / "user" / "workspace" / "skills"
        )
        if workspace_root is not None:
            contained(workspace_root, workspace_root / "skills")
        rows = []
        owner = storage_owner(principal, administrative)
        for service, source in skill_metadata_sources(
            account_root=account_root,
            admin_root=paths.ADMIN_WORKSPACE_ROOT / "user" / "workspace",
            workspace_root=workspace_root,
        ):
            for item in service.list_skills(strict=True):
                if source in {"workspace", "account"}:
                    policy_id = qualify(
                        owner, "skill", item.name, workspace_id if source == "workspace" else ""
                    )
                    owned = True
                else:
                    policy_id = f"{source}:skill:{item.name}"
                    owned = source == "builtin"
                rows.append((item.name, policy_id, owned))
        return rows

    if kind is ResourceType.persona:
        from deeptutor.services.persona.service import PersonaService

        own, _ = owner_paths(principal, administrative, account_only=True)
        own_root = contained(own.workspace_root, own.get_workspace_dir() / "personas")
        own_service = PersonaService(root=own_root)
        admin_root = paths.ADMIN_WORKSPACE_ROOT / "user" / "workspace" / "personas"
        contained(paths.ADMIN_WORKSPACE_ROOT, admin_root)
        own_rows = [
            (
                item.name,
                qualify(storage_owner(principal, administrative), "persona", item.name),
                True,
            )
            for item in own_service.list_personas(strict=True)
        ]
        shared_rows = [
            (item.name, f"admin:persona:{item.name}", False)
            for item in PersonaService(root=admin_root).list_personas(strict=True)
        ]
        own_names = {row[0] for row in own_rows}
        return own_rows + [row for row in shared_rows if row[0] not in own_names]

    if kind is ResourceType.session:
        from deeptutor.services.session.sqlite_reader import SQLiteSessionReader

        own, _ = owner_paths(principal, administrative)
        reader = SQLiteSessionReader(contained(own.workspace_root, own.get_chat_history_db()))
        # The public sentinel is store-scoped; history is not a policy catalog.
        reader.list_sessions(limit=1)
        return []

    if kind is ResourceType.mcp_tool:
        from deeptutor.services.mcp.manager import SHARED_OWNER, get_mcp_manager

        if principal.user_id == SHARED_OWNER:
            raise Denied("owner_scope")
        manager = get_mcp_manager()
        metadata_candidates = getattr(manager, "tool_metadata_candidates", None)
        if callable(metadata_candidates):
            names_by_owner = {
                owner: metadata_candidates(owner) for owner in (principal.user_id, SHARED_OWNER)
            }
        else:
            # Lightweight manager doubles may expose only live adapters.
            if hasattr(manager, "_started") and not manager._started:
                return []
            names_by_owner = {
                owner: tuple(
                    adapter.get_definition().name for adapter in manager.adapters_for(owner)
                )
                for owner in (principal.user_id, SHARED_OWNER)
            }
        rows = []
        for owner in (principal.user_id, SHARED_OWNER):
            for name in names_by_owner[owner]:
                canonical = f"{owner}:{name}"
                rows.append((canonical, canonical, owner == principal.user_id))
        return rows

    raise Denied("unsupported_request")


def resolve(principal, action, resource, administrative=False):
    """Resolve availability and storage ownership without legacy authorization."""
    resolver = {
        ResourceType.knowledge_base: knowledge,
        ResourceType.model: model,
        ResourceType.skill: file_resource,
        ResourceType.persona: file_resource,
        ResourceType.session: session,
        ResourceType.mcp_tool: mcp,
    }.get(resource.type)
    if resolver is None:
        raise Denied("unsupported_request")
    return resolver(principal, action, resource, administrative)
