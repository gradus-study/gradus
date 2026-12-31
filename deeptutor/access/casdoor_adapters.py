"""Facade projections joining Casdoor decisions to Gradus-owned metadata."""

from __future__ import annotations

from deeptutor.core.errors import AccessError
from deeptutor.services.i18n import t

from .account import current_principal, principal_by_id
from .entry import Action, Busy, Forbidden, Resource, ResourceType


def _principal(uid=None):
    principal = principal_by_id(uid) if uid else current_principal()
    if principal is None:
        raise Forbidden("Account unavailable")
    return principal


def _busy():
    """A retryable refusal: it says nothing about whether the resource exists."""
    return AccessError(status_code=503, detail="Access check is busy; retry shortly")


class _ListingRefused(AccessError):
    """The account may list nothing; asking again would not change that."""

    def __init__(self):
        super().__init__(status_code=503, detail="Knowledge listing unavailable")


def knowledge_scope(backend, *, granted=True):
    """The caller's knowledge scope, or None when refused; AccessError 503 when undecided."""
    try:
        return backend.knowledge_scope(_principal(), granted=granted)
    except Busy:
        raise _busy() from None


def _model_principal(name, args, kwargs):
    if name == "has_capability_access":
        uid = args[1] if len(args) > 1 else kwargs.get("user_id")
    elif name == "redacted_model_access":
        uid = args[0] if args else kwargs.get("user_id")
    else:
        uid = None
    return _principal(uid)


def _model_resource(args, kwargs):
    return Resource(ResourceType.model, args[0] if args else kwargs["capability"])


def _project_models(name, args, kwargs, models):
    """Shape one Casdoor model projection as the named legacy return value."""
    if name == "redacted_model_access":
        return models
    rows = models["llm"]
    if name == "allowed_llm_options":
        return {
            "active": next(
                (
                    {key: row[key] for key in ("profile_id", "model_id")}
                    for row in rows
                    if row.get("is_active_default")
                ),
                None,
            ),
            "options": [{**row, "label": row["name"], "model_name": row["name"]} for row in rows],
        }
    selection = args[0] if args else kwargs.get("selection")
    for row in rows:
        if all(row.get(key) == selection.get(key) for key in ("profile_id", "model_id")):
            return selection
    raise Forbidden(t("model.selection_denied"))


def _empty_selection(name, args, kwargs):
    return name == "apply_allowed_llm_selection" and not (
        args[0] if args else kwargs.get("selection")
    )


def _models(backend, name, args, kwargs):
    if _empty_selection(name, args, kwargs):
        return args[0] if args else kwargs.get("selection")
    principal = _model_principal(name, args, kwargs)
    if name == "has_capability_access":
        return backend.check(
            principal, Action.use, _model_resource(args, kwargs), raise_busy=True
        ).allowed
    return _project_models(name, args, kwargs, backend.models(principal))


async def _amodels(backend, name, args, kwargs):
    if _empty_selection(name, args, kwargs):
        return args[0] if args else kwargs.get("selection")
    principal = _model_principal(name, args, kwargs)
    if name == "has_capability_access":
        decision = await backend.acheck(
            principal, Action.use, _model_resource(args, kwargs), raise_busy=True
        )
        return decision.allowed
    return _project_models(name, args, kwargs, await backend.amodels(principal))


def knowledge_scope_rows(backend):
    """List the current scope's knowledge bases in the legacy row shape.

    Own libraries come from the caller's storage scope; shared administrator
    libraries are those Casdoor lets the caller read. Administrators list the
    shared catalog as their own. Libraries that other accounts granted to the
    caller follow, under the id that names their owner.

    Raises:
        AccessError: 503 when the account, storage scope or policy is unavailable;
            a partial listing is never returned.
    """
    scope = knowledge_scope(backend)
    if scope is None:
        raise _ListingRefused
    return _knowledge_scope_rows(scope)


def knowledge_scope_rows_with_status(backend):
    scope = knowledge_scope(backend)
    if scope is None:
        raise _ListingRefused
    return _knowledge_scope_rows(scope), scope.shared_unreadable


def _knowledge_scope_rows(scope):
    from deeptutor.knowledge.kb_types import LINKED_KB_TYPE, is_connected_kb
    from deeptutor.multi_user.knowledge_access import _manager_for

    admin = scope.administrative
    manager = _manager_for(str(scope.root.resolve()))
    names = manager.list_knowledge_bases()
    entries = manager.config.get("knowledge_bases", {})
    # Keep unsupported pointers in the owner catalog for safe removal, not selection.
    names = [
        name
        for name in names
        if not is_connected_kb(entries.get(name)) or entries[name].get("type") == LINKED_KB_TYPE
    ]
    items = [
        {
            "id": f"admin:kb:{name}" if admin else f"user:kb:{name}",
            "name": name,
            "source": "admin" if admin else "user",
            "assigned": False,
            "read_only": False,
            "provenance_label": "Admin workspace" if admin else "Created by you",
        }
        for name in names
    ]
    items += [
        {
            "id": f"admin:kb:{name}",
            "name": name,
            "source": "admin",
            "assigned": True,
            "read_only": True,
            "available": True,
            "provenance_label": "Shared library",
        }
        for name in scope.shared
    ]
    items += [
        {
            "id": library.id,
            "name": library.name,
            "source": "user",
            "assigned": True,
            "read_only": not library.writable,
            "available": True,
            "provenance_label": "Shared library",
        }
        for library in scope.granted
    ]
    return items


def _knowledge(backend, name, args, kwargs, *, in_scope=False):
    if name == "list_visible_knowledge_bases":
        from deeptutor.multi_user.knowledge_access import list_visible_knowledge_bases

        try:
            # Workspace selection, moved aliases and account agents stay as in
            # legacy mode; only the per-scope listing is authorized by Casdoor.
            return list_visible_knowledge_bases(own_listing=lambda: knowledge_scope_rows(backend))
        except _ListingRefused:
            return []
    rid = args[0] if args else kwargs.get("kb_ref")
    if rid is None and name not in {"resolve_kb", "assert_writable"}:
        return None
    action = (
        Action.write
        if name == "assert_writable" or kwargs.get("require_write")
        else (Action.use if name == "resolve_for_rag" else Action.read)
    )

    def project(resource):
        if name in {"resolve_kb", "assert_writable", "resolve_for_rag"}:
            return resource
        if name == "resolve_kb_metadata":
            return {"name": resource.name, **resource.metadata}
        from deeptutor.knowledge.manifest import MANIFEST_NOTE_LIMIT, build_manifest, document_root

        if name == "resolve_kb_manifest":
            return build_manifest(
                name=resource.name,
                kb_dir=resource.base_dir / resource.name,
                entry=resource.metadata,
                limit=kwargs.get("limit", MANIFEST_NOTE_LIMIT),
                pattern=kwargs.get("pattern", ""),
            )
        root = document_root(resource.base_dir / resource.name, resource.metadata)
        if root is None:
            return None
        rel_path = args[1] if len(args) > 1 else kwargs["rel_path"]
        path = (root / rel_path).resolve()
        return path if path.is_relative_to(root.resolve()) and path.is_file() else None

    try:
        if not in_scope:
            from deeptutor.multi_user.knowledge_access import resolve_kb

            resource = resolve_kb(rid or "", require_write=action is Action.write)
            if action is Action.use and resource.assigned:
                from deeptutor.multi_user.audit import log_usage

                log_usage("knowledge_base", resource.id, "rag_query")
            return project(resource)
        return backend.resolve(
            _principal(), action, Resource(ResourceType.knowledge_base, rid or ""), project=project
        )
    except Busy:
        raise _busy() from None
    except Forbidden:
        if name in {"resolve_kb_metadata", "resolve_kb_manifest", "resolve_kb_document_path"}:
            return None
        # Match the retired resolver: a bare name or an own-namespace ref is
        # looked up among the libraries the user can read, so an unreadable
        # one is simply not found (404). A library the user can read but not
        # write stays 403, as does a qualified shared ref.
        if in_scope and not str(rid or "").startswith("admin:kb:"):
            readable = False
            if action is not Action.read:
                try:
                    backend.resolve(
                        _principal(),
                        Action.read,
                        Resource(ResourceType.knowledge_base, rid or ""),
                        project=lambda resource: resource,
                    )
                    readable = True
                except Busy:
                    raise _busy() from None
                except Forbidden:
                    readable = False
            if not readable:
                raise AccessError(status_code=404, detail="Knowledge base not found") from None
        # Preserve the administrator's missing-resource response after a fresh
        # Casdoor management check. A policy outage or ordinary user's denial
        # must never become an existence probe.
        principal = _principal()
        if (
            in_scope
            and backend.check(principal, Action.manage, Resource(ResourceType.system, "*")).allowed
        ):
            from .casdoor_client import Denied
            from .casdoor_resources import knowledge

            try:
                knowledge(
                    principal,
                    action,
                    Resource(ResourceType.knowledge_base, rid or ""),
                    administrative=True,
                )
            except Denied as exc:
                if str(exc) == "owner_unavailable":
                    raise AccessError(status_code=404, detail="Knowledge base not found") from None
        raise AccessError(status_code=403, detail="Knowledge base access denied") from None
    except AccessError as exc:
        if name in {
            "resolve_kb_metadata",
            "resolve_kb_manifest",
            "resolve_kb_document_path",
        } and exc.status_code in {403, 404, 503}:
            if exc.status_code == 503 and name == "resolve_kb_document_path":
                raise
            if exc.status_code == 503 and name == "resolve_kb_metadata":
                from .knowledge import KB_METADATA_BUSY

                return KB_METADATA_BUSY
            return None
        raise


def _shared_mcp(visible):
    if visible == "all":
        return None
    # Owner overlays are authorized separately by authorize_mcp_tools.
    # An owned name must never grant a same-name deployment adapter.
    return {name.split(":", 1)[1] for name in visible if name.startswith("_shared:")}


async def adispatch(backend, module, name, args, kwargs):
    """Return (handled, result) for projections with a native async backend operation.

    Unhandled names run their synchronous dispatch in a worker thread instead.
    """
    if module.endswith(".tool_access") and name != "combine_whitelists":
        principal = _principal()
        if name == "exec_override":
            return True, await backend.aexec_override(principal)
        if name == "allowed_mcp_tools":
            return True, _shared_mcp(await backend.alist_visible(principal, ResourceType.mcp_tool))
        return True, await backend.atools(principal)
    if module.endswith(".model_access") and name != "is_owner_bound":
        return True, await _amodels(backend, name, args, kwargs)
    return False, None


def dispatch(backend, module, name, args, kwargs):
    """Return (handled, result); only pure helpers may retain legacy delegation."""
    if module.endswith(".tool_access") and name != "combine_whitelists":
        principal = _principal()
        if name == "exec_override":
            return True, backend.exec_override(principal)
        if name == "allowed_mcp_tools":
            return True, _shared_mcp(backend.list_visible(principal, ResourceType.mcp_tool))
        return True, backend.tools(principal)
    if module.endswith(".model_access") and name != "is_owner_bound":
        return True, _models(backend, name, args, kwargs)
    if module.endswith(".knowledge_access") and name in {
        "resolve_kb",
        "assert_writable",
        "resolve_for_rag",
        "resolve_kb_metadata",
        "resolve_kb_manifest",
        "list_visible_knowledge_bases",
        "resolve_kb_document_path",
    }:
        return True, _knowledge(backend, name, args, kwargs)
    if module.endswith(".knowledge_access") and name in {
        "current_kb_base_dir",
        "current_kb_manager",
        "account_kb_manager",
    }:
        try:
            paths = backend.storage_paths(_principal(), account_only=name == "account_kb_manager")
        except Busy:
            raise _busy() from None
        root = paths.get_knowledge_bases_root()
        if name == "current_kb_base_dir":
            return True, root
        from deeptutor.multi_user.knowledge_access import _manager_for

        return True, _manager_for(str(root.resolve()))
    if module.endswith(".skill_access"):
        if name == "assert_skill_allowed":
            rid = args[0] if args else kwargs["name"]
            try:
                backend.require(_principal(), Action.read, Resource(ResourceType.skill, rid))
            except Forbidden:
                raise AccessError(status_code=403, detail="Skill access denied") from None
            return True, None
        from deeptutor.multi_user.skill_access import _admin_skill_service

        principal = _principal(args[0] if args else kwargs.get("user_id"))
        visible = backend.list_visible(principal, ResourceType.skill)
        rows = [
            {**item.to_dict(), "source": "admin", "assigned": True, "read_only": True}
            for item in _admin_skill_service().list_skills()
            if item.name in visible
            and backend.check(
                principal,
                Action.read,
                Resource(ResourceType.skill, "admin:skill:" + item.name),
                raise_busy=True,
            ).allowed
        ]
        return True, {row["name"] for row in rows} if name == "assigned_skill_ids" else rows
    if module.endswith(".grants") and name == "load_grant":
        from .casdoor_grants import load_grant

        try:
            return True, load_grant(args[0] if args else kwargs["user_id"])
        except Exception as exc:
            raise Forbidden("Grant configuration unavailable") from exc
    return False, None
