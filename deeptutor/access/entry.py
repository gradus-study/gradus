"""Casdoor authorization entry points; unavailable policy services deny access."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Literal, TypeAlias

from .account import Principal


class ResourceType(str, Enum):
    knowledge_base = "knowledge_base"
    model = "model"
    tool = "tool"
    mcp_tool = "mcp_tool"
    skill = "skill"
    session = "session"
    persona = "persona"
    system = "system"


@dataclass(frozen=True, slots=True)
class Resource:
    type: ResourceType
    id: str


class Action(str, Enum):
    read = "read"
    write = "write"
    use = "use"
    manage = "manage"


@dataclass(frozen=True, slots=True)
class Decision:
    allowed: bool
    reason: str


class Forbidden(PermissionError):
    """A required authorization decision was denied."""


class Busy(Forbidden):
    """No decision was reached in time; denied, but worth retrying."""


Visible: TypeAlias = Literal["all"] | frozenset[str]
_CASDOOR_BACKEND = None


def _casdoor():
    global _CASDOOR_BACKEND
    if _CASDOOR_BACKEND is None:
        from .casdoor_backend import CasdoorBackend

        _CASDOOR_BACKEND = CasdoorBackend()
    return _CASDOOR_BACKEND


def check(principal: Principal, action: Action, resource: Resource) -> Decision:
    return _casdoor().check(principal, action, resource)


def require(principal: Principal, action: Action, resource: Resource) -> None:
    decision = check(principal, action, resource)
    if not decision.allowed:
        raise Forbidden(decision.reason)


def require_create_library(principal: Principal) -> None:
    """Require the Casdoor permission for creating a library."""
    decision = _casdoor().check(
        principal,
        Action.use,
        Resource(ResourceType.system, "create-knowledge-base"),
        raise_busy=True,
    )
    if not decision.allowed:
        raise Forbidden(decision.reason)


async def acheck(principal: Principal, action: Action, resource: Resource) -> Decision:
    return await _casdoor().acheck(principal, action, resource)


async def arequire(principal: Principal, action: Action, resource: Resource) -> None:
    decision = await acheck(principal, action, resource)
    if not decision.allowed:
        raise Forbidden(decision.reason)


def list_visible(principal: Principal, resource_type: ResourceType) -> Visible:
    """What the account may use; empty when it may use nothing.

    Raises:
        Busy: nothing was decided, so the list must not be shown as empty.
    """
    return _casdoor().list_visible(principal, resource_type)


async def alist_visible(principal: Principal, resource_type: ResourceType) -> Visible:
    """Await :func:`list_visible` without a synchronous check on the event loop."""
    return await _casdoor().alist_visible(principal, resource_type)


def record_usage(
    principal: Principal, resource: Resource, quantity: float, unit: str,
) -> None:
    from deeptutor.multi_user.audit import log_usage

    from .account import account_context

    with account_context(principal.user_id):
        log_usage(
            resource.type.value, resource.id, "usage",
            extra={"quantity": quantity, "unit": unit},
        )


__all__ = [
    "Action", "Busy", "Decision", "Forbidden", "Resource", "ResourceType", "Visible",
    "check", "acheck", "arequire", "alist_visible", "list_visible", "record_usage", "require",
]
