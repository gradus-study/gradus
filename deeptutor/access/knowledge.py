"""Access-checked knowledge resources and their existing read projections.

These operations resolve once in the active workspace. A separate check would
lose the resolved resource, can switch workspace, and can duplicate usage audit.
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import AbstractContextManager
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from deeptutor.knowledge.manifest import MANIFEST_NOTE_LIMIT
from deeptutor.multi_user.knowledge_access import DEFAULT_KB_ALIASES as DEFAULT_KB_ALIASES

from ._delegation import _awaitable, _delegate

if TYPE_CHECKING:
    from deeptutor.knowledge.manager import KnowledgeBaseManager
    from deeptutor.knowledge.manifest import KbManifest
    from deeptutor.multi_user.models import KnowledgeResource


@_delegate("deeptutor.multi_user.knowledge_access")
def resolve_kb(kb_ref: str, *, require_write: bool = False) -> KnowledgeResource:
    """Resolve a readable or writable KB in the current request and workspace.

    Args:
        kb_ref: Existing bare or qualified KB reference, including default aliases.
        require_write: Require the existing ownership and write policy.

    Returns:
        The authorized resource, retaining its source, name and base directory.

    Raises:
        AccessError: The existing resolver's status and detail are preserved.
    """


@_delegate("deeptutor.multi_user.knowledge_access")
def assert_writable(kb_ref: str) -> KnowledgeResource:
    """Resolve a writable KB, preserving AccessError status and detail on denial."""


@_delegate("deeptutor.multi_user.knowledge_access")
def resolve_for_rag(kb_ref: str | None) -> KnowledgeResource | None:
    """Resolve a RAG resource once, retaining usage audit and unresolved None fallback.

    Raises:
        AccessError: The resolver rejects the reference with its original payload.
    """


# An empty, falsy answer, so every caller treats the library as unavailable;
# compare by identity to learn that asking again may succeed.
KB_METADATA_BUSY: Mapping[str, Any] = MappingProxyType({})


@_delegate("deeptutor.multi_user.knowledge_access")
def resolve_kb_metadata(kb_ref: str | None) -> dict[str, Any] | None:
    """Return readable KB metadata, or None for a missing or inaccessible reference.

    ``KB_METADATA_BUSY`` means the access check had no capacity to decide.
    """


@_delegate("deeptutor.multi_user.knowledge_access")
def resolve_kb_manifest(
    kb_ref: str | None, *, limit: int = MANIFEST_NOTE_LIMIT, pattern: str = ""
) -> KbManifest | None:
    """Return the access-checked document inventory in the active workspace.

    Args:
        kb_ref: KB reference, or None to return None.
        limit: Maximum inventory notes; the underlying default is retained.
        pattern: Existing document filter syntax.

    Returns:
        The inventory, or None for a missing or inaccessible reference.
    """


@_delegate("deeptutor.multi_user.knowledge_access")
def list_visible_knowledge_bases() -> list[dict[str, Any]]:
    """Return existing visible KB rows, retaining order and availability metadata.

    Raises:
        AccessError: 503 when nothing was decided; an empty list means there are none.
    """


@_delegate("deeptutor.multi_user.knowledge_access")
def current_kb_base_dir() -> Path:
    """Keep the active workspace's existing knowledge storage root."""


@_delegate("deeptutor.multi_user.knowledge_access")
def admin_kb_base_dir() -> Path:
    """Return the shared administrator library root without switching accounts."""


@_delegate("deeptutor.multi_user.knowledge_access")
def current_kb_manager() -> KnowledgeBaseManager:
    """Keep the manager for the active workspace, including its existing cache."""


@_delegate("deeptutor.multi_user.knowledge_access")
def account_kb_manager() -> KnowledgeBaseManager:
    """Keep account-owned subagents independent of the active content workspace."""


@_delegate("deeptutor.multi_user.knowledge_access")
def admin_kb_manager() -> KnowledgeBaseManager:
    """Keep the shared administrator catalog used by existing owner operations."""


@_delegate("deeptutor.multi_user.knowledge_access")
def manager_for_resource(resource: KnowledgeResource) -> KnowledgeBaseManager:
    """Use an already resolved resource's storage root without resolving or auditing again."""


@_delegate("deeptutor.multi_user.knowledge_access")
def resolve_kb_document_path(kb_ref: str | None, rel_path: str) -> Path | None:
    """Retain document containment checks and the inaccessible-resource None fallback."""


@_awaitable(resolve_kb)
async def aresolve_kb(kb_ref: str, *, require_write: bool = False) -> KnowledgeResource:
    """Await :func:`resolve_kb` without a synchronous check on the event loop."""


@_awaitable(resolve_for_rag)
async def aresolve_for_rag(kb_ref: str | None) -> KnowledgeResource | None:
    """Await :func:`resolve_for_rag`, retaining its usage audit and None fallback."""


@_awaitable(resolve_kb_metadata)
async def aresolve_kb_metadata(kb_ref: str | None) -> dict[str, Any] | None:
    """Await :func:`resolve_kb_metadata` without a synchronous check on the event loop."""


@_awaitable(list_visible_knowledge_bases)
async def alist_visible_knowledge_bases() -> list[dict[str, Any]]:
    """Await :func:`list_visible_knowledge_bases` without a synchronous check on the event loop."""


@_awaitable(current_kb_manager)
async def acurrent_kb_manager() -> KnowledgeBaseManager:
    """Await :func:`current_kb_manager` without a synchronous check on the event loop."""


def single_access_decision() -> AbstractContextManager[None]:
    """Resolve storage scope and library as one decision, without repeated remote questions.

    Wrap only the lookups that together answer one request's access question.
    Every check still runs; see ``casdoor_backend.single_decision``.
    """
    from .casdoor_backend import single_decision

    return single_decision()


def resolve_kb_in_scope(kb_ref: str, *, require_write: bool = False) -> KnowledgeResource:
    """Apply the existing inner resolver after the workspace adapter selects a scope.

    Calling the outer resolver here would reenter workspace resolution.
    """
    from .casdoor_adapters import _knowledge
    from .entry import _casdoor

    return _knowledge(
        _casdoor(), "resolve_kb", (kb_ref,), {"require_write": require_write}, in_scope=True
    )


def list_knowledge_bases_in_scope() -> list[dict[str, Any]]:
    """Keep the inner access-filtered listing for each scope in a workspace catalog.

    Raises:
        AccessError: 503 under Casdoor when the scope or policy is unavailable.
    """
    from .entry import _casdoor

    backend = _casdoor()
    from .casdoor_adapters import knowledge_scope_rows

    return knowledge_scope_rows(backend)


def list_knowledge_bases_in_scope_with_status() -> tuple[list[dict[str, Any]], bool]:
    """List the current scope and whether the shared catalog was unreadable."""
    from .casdoor_adapters import knowledge_scope_rows_with_status
    from .entry import _casdoor

    return knowledge_scope_rows_with_status(_casdoor())


def split_kb_reference(value: str) -> tuple[str | None, str]:
    """Preserve legacy resource-prefix parsing for workspace selection matching."""
    from deeptutor.multi_user.knowledge_access import _strip_resource_prefix

    return _strip_resource_prefix(value)


def assigned_admin_names() -> set[str]:
    """Return assigned administrator-library names for course-source filtering.

    Raises:
        AccessError: 503 when nothing was decided.
    """
    from .entry import _casdoor

    backend = _casdoor()
    from .casdoor_adapters import knowledge_scope

    scope = knowledge_scope(backend, granted=False)
    return set() if scope is None or scope.administrative else set(scope.shared)


def invalidate_default_shared_libraries() -> None:
    """Casdoor checks library metadata afresh on every request."""

