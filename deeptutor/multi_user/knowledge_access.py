# Modified by the Gradus project, 2026.
"""Knowledge-base visibility and write guards for the multi-user layer."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from deeptutor.knowledge.manager import KnowledgeBaseManager

from deeptutor.access.account import get_current_user
from deeptutor.core.errors import AccessError
from deeptutor.knowledge.kb_types import SUBAGENT_KB_TYPE
from deeptutor.knowledge.manifest import (
    MANIFEST_NOTE_LIMIT,
    KbManifest,
    build_manifest,
    document_root,
)

from .models import KnowledgeResource
from .paths import get_account_path_service, get_admin_path_service, get_current_path_service

ADMIN_PREFIX = "admin:kb:"
USER_PREFIX = "user:kb:"
DEFAULT_KB_ALIASES = {"", "default", "current", "selected", "默认", "默认知识库", "当前知识库"}


@lru_cache(maxsize=128)
def _cached_manager(base_dir: str) -> KnowledgeBaseManager:
    from deeptutor.modules.catalog import require_module

    require_module("knowledge")
    from deeptutor.knowledge.manager import KnowledgeBaseManager

    return KnowledgeBaseManager(base_dir=base_dir)


def _manager_for(base_dir: str) -> KnowledgeBaseManager:
    """The one shared manager for ``base_dir``; callers compare it by identity.

    Threads that miss the cache together each build a manager and the cache keeps
    the first, so read it back. No lock is held while building: the constructor
    takes the catalog file lock, which another caller may already hold.
    """
    _cached_manager(base_dir)
    return _cached_manager(base_dir)


def current_kb_base_dir() -> Path:
    from deeptutor.services.workspace.knowledge import library_request

    from .paths import get_account_path_service

    paths = get_account_path_service() if library_request.get() else get_current_path_service()
    return paths.get_knowledge_bases_root()


def admin_kb_base_dir() -> Path:
    return get_admin_path_service().get_knowledge_bases_root()


def current_kb_manager() -> KnowledgeBaseManager:
    return _manager_for(str(current_kb_base_dir().resolve()))


def account_kb_manager() -> KnowledgeBaseManager:
    """The account library, even when the request is workspace-scoped."""
    paths = get_account_path_service()
    return _manager_for(str(paths.get_knowledge_bases_root().resolve()))


def admin_kb_manager() -> KnowledgeBaseManager:
    return _manager_for(str(admin_kb_base_dir().resolve()))


def _strip_resource_prefix(value: str) -> tuple[str | None, str]:
    raw = str(value or "").strip()
    if raw.startswith(ADMIN_PREFIX):
        return "admin", raw[len(ADMIN_PREFIX) :]
    if raw.startswith(USER_PREFIX):
        return "user", raw[len(USER_PREFIX) :]
    return None, raw








def resolve_kb(kb_ref: str, *, require_write: bool = False) -> KnowledgeResource:
    from deeptutor.services.workspace.context import current_workspace_id
    from deeptutor.services.workspace.knowledge import (
        canonical_kb_id,
        learning_source_kbs,
        library_request,
        parse_kb_id,
        qualified_kb_id,
        resolve_qualified,
        resolve_selected,
    )
    from deeptutor.services.workspace.resources import current_resources

    if not require_write and kb_ref in learning_source_kbs.get():
        return resolve_qualified(kb_ref)
    selected = None if library_request.get() else current_resources().knowledge_bases
    if selected is not None:
        return resolve_selected(kb_ref, selected, require_write=require_write)
    if parse_kb_id(kb_ref) is not None or canonical_kb_id(kb_ref) != kb_ref:
        return resolve_qualified(kb_ref, require_write=require_write)
    if kb_ref and not kb_ref.startswith((ADMIN_PREFIX, USER_PREFIX)):
        previous_id = qualified_kb_id(kb_ref, current_workspace_id())
        if canonical_kb_id(previous_id) != previous_id:
            return resolve_qualified(previous_id, require_write=require_write)
    return _resolve_kb(kb_ref, require_write=require_write)


def _resolve_kb(kb_ref: str, *, require_write: bool = False) -> KnowledgeResource:
    from deeptutor.access.knowledge import resolve_kb_in_scope

    return resolve_kb_in_scope(kb_ref, require_write=require_write)


def _resolve_default_or_name(manager: KnowledgeBaseManager, name: str) -> str:
    requested = str(name or "").strip()
    names = manager.list_knowledge_bases()
    if requested and requested in names:
        return requested
    if requested.lower() in DEFAULT_KB_ALIASES:
        default_kb = manager.get_default()
        if default_kb and default_kb in names:
            return default_kb
        raise AccessError(status_code=404, detail="No default knowledge base is configured")
    raise AccessError(status_code=404, detail=f"Knowledge base '{requested}' not found")


def manager_for_resource(resource: KnowledgeResource) -> KnowledgeBaseManager:
    return _manager_for(str(resource.base_dir.resolve()))


def list_visible_knowledge_bases(
    *, own_listing: Callable[[], list[dict[str, Any]]] | None = None
) -> list[dict[str, Any]]:
    """List visible KBs; ``own_listing`` replaces the per-scope listing (Casdoor mode)."""
    from deeptutor.services.workspace.context import current_workspace_id
    from deeptutor.services.workspace.knowledge import (
        canonical_kb_id,
        knowledge_catalog,
        library_request,
        library_viewer,
        move_aliases,
        parse_kb_id,
    )
    from deeptutor.services.workspace.resources import current_resources

    if library_request.get():
        viewer = library_viewer.get()
        catalog_rows = knowledge_catalog()
        if viewer is None:
            return catalog_rows
        return [item for item in catalog_rows if item["workspace_id"] == viewer]
    selected = current_resources().knowledge_bases
    if selected is None:
        own = (own_listing or _list_visible_knowledge_bases)()
        origin = current_workspace_id()
        moved_refs = {
            canonical_kb_id(old_id)
            for old_id in move_aliases()
            if (parsed := parse_kb_id(old_id)) is not None and parsed[0] == origin
        }
        if not moved_refs:
            return _with_account_subagents(own, origin=origin)
        catalog = {item["id"]: item for item in knowledge_catalog()}
        existing = {item["id"] for item in own}
        return _with_account_subagents(
            own + [catalog[rid] for rid in sorted(moved_refs - existing) if rid in catalog],
            origin=origin,
        )
    catalog = {item["id"]: item for item in knowledge_catalog()}
    return [
        catalog[rid]
        for rid in dict.fromkeys(canonical_kb_id(ref) for ref in selected)
        if rid in catalog
    ]


def _with_account_subagents(items: list[dict[str, Any]], *, origin: str) -> list[dict[str, Any]]:
    """Add account-level agent connectors while preserving KB isolation.

    Connected agents are live delegates rather than document catalogs. They are
    shared with every workspace in inherit mode, while an explicit workspace KB
    selection remains authoritative.
    """
    if not origin:
        return items
    existing = {item["id"] for item in items}
    result = list(items)
    manager = account_kb_manager()
    for name in manager.list_knowledge_bases():
        meta = manager.get_metadata(name)
        if not isinstance(meta, dict) or meta.get("type") != SUBAGENT_KB_TYPE:
            continue
        rid = f"account:kb:{name}"
        if rid in existing:
            continue
        result.append(
            {
                "id": rid,
                "name": name,
                "source": "admin" if get_current_user().is_admin else "user",
                "assigned": False,
                "read_only": False,
                "provenance_label": "Account library",
            }
        )
    return result


def _list_visible_knowledge_bases() -> list[dict[str, Any]]:
    from deeptutor.access.knowledge import list_knowledge_bases_in_scope

    return list_knowledge_bases_in_scope()


def assert_writable(kb_ref: str) -> KnowledgeResource:
    return resolve_kb(kb_ref, require_write=True)


def resolve_for_rag(kb_ref: str | None) -> KnowledgeResource | None:
    if not kb_ref:
        return None
    resource = resolve_kb(kb_ref, require_write=False)
    if resource.assigned:
        from .audit import log_usage

        log_usage("knowledge_base", resource.id, "rag_query")
    return resource


def resolve_kb_metadata(kb_ref: str | None) -> dict[str, Any] | None:
    """Access-checked KB metadata (``type`` / ``vault_path`` / …) for ``kb_ref``.

    Returns ``None`` when the reference is empty or not accessible to the
    current user. A pure read with no usage audit (unlike
    :func:`resolve_for_rag`) — safe to call while resolving capability bindings.
    """
    if not kb_ref:
        return None
    try:
        resource = resolve_kb(str(kb_ref), require_write=False)
    except AccessError:
        return None
    manager = _manager_for(str(resource.base_dir.resolve()))
    return manager.get_metadata(resource.name)


def resolve_kb_manifest(
    kb_ref: str | None,
    *,
    limit: int = MANIFEST_NOTE_LIMIT,
    pattern: str = "",
) -> KbManifest | None:
    """Access-checked document inventory for ``kb_ref`` (``None`` if inaccessible).

    The one seam through which the chat manifest and the ``kb_files`` tool read
    a KB's document set, so neither can bypass the per-user visibility rules
    :func:`resolve_kb` enforces. A pure read with no usage audit, mirroring
    :func:`resolve_kb_metadata`; it touches the filesystem, so async callers
    should hand it to a worker thread.
    """
    if not kb_ref:
        return None
    try:
        resource = resolve_kb(str(kb_ref), require_write=False)
    except AccessError:
        return None
    manager = _manager_for(str(resource.base_dir.resolve()))
    entry = manager.get_kb_entry(resource.name)
    if entry is None:
        return None
    return build_manifest(
        name=resource.name,
        kb_dir=resource.base_dir / resource.name,
        entry=entry,
        limit=limit,
        pattern=pattern,
    )


@dataclass(frozen=True)
class KbDocumentToc:
    """One accessible document's persisted reader TOC.

    :meth:`resolve` is the access-checked seam. ``None`` from it means the KB is
    inaccessible; an accessible KB whose document has no fresh persisted TOC
    returns an instance with ``catalog=None``, so the caller can tell "no
    permission" apart from "nothing cached yet".
    """

    kb_name: str
    document: str
    catalog: Any

    @classmethod
    def resolve(cls, kb_ref: str | None, document: str) -> KbDocumentToc | None:
        """Access-checked persisted reader TOC for one document in ``kb_ref``.

        Uses the same :func:`resolve_kb` visibility gate as
        :func:`resolve_kb_manifest` and ``kb_files``. ``document`` is the POSIX
        path relative to the library's document root — exactly the identifier
        ``kb_files`` reports. The catalogue itself is read through
        ``TreeCatalogBuilder.cached_document_sections``, the same persisted-TOC
        reader behind the reader's ``/book-catalog`` route; this never parses or
        rebuilds the book.
        """
        key = str(document or "").strip()
        if not kb_ref or not key:
            return None
        try:
            resource = resolve_kb(str(kb_ref), require_write=False)
        except AccessError:
            return None
        from deeptutor.services.rag.pipelines.library_search.tree_fallback import (
            TreeCatalogBuilder,
        )

        catalog = TreeCatalogBuilder.cached_document_sections(resource, key)
        return cls(kb_name=resource.name, document=key, catalog=catalog)


def resolve_kb_document_path(kb_ref: str | None, rel_path: str) -> Path | None:
    """Access-checked path to one document inside ``kb_ref``.

    The seam a caller uses to *read a single file* the learner picked out of a
    knowledge base, rather than retrieving passages from the whole thing. Same
    visibility rules as :func:`resolve_kb_manifest`, and ``rel_path`` is
    resolved against the KB's own document root and then re-checked to be
    inside it — the value arrives from a client (and, for a generated outline,
    has passed through a model), so ``..`` and absolute paths must not be able
    to reach a file the KB does not own.

    ``None`` when the KB is inaccessible, has no local documents (a connected
    external resource), or the path is not a file inside it.
    """
    if not kb_ref or not str(rel_path or "").strip():
        return None
    try:
        resource = resolve_kb(str(kb_ref), require_write=False)
    except AccessError:
        return None
    manager = _manager_for(str(resource.base_dir.resolve()))
    entry = manager.get_kb_entry(resource.name)
    if entry is None:
        return None
    root = document_root(resource.base_dir / resource.name, entry)
    if root is None or not root.is_dir():
        return None
    try:
        resolved_root = root.resolve()
        candidate = (root / str(rel_path).strip()).resolve()
    except OSError:
        return None
    if not candidate.is_relative_to(resolved_root) or not candidate.is_file():
        return None
    return candidate
