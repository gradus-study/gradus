"""Granted model listings and selection validation for the request account."""

from __future__ import annotations

from typing import Any

from ._delegation import _awaitable, _delegate


@_delegate("deeptutor.multi_user.model_access")
def allowed_llm_options() -> dict[str, Any]:
    """Return the existing active selection and available model options.

    Like the other listings here, raises ``Busy`` when nothing was decided.
    """


@_delegate("deeptutor.multi_user.model_access")
def has_capability_access(capability: str, user_id: str | None = None) -> bool:
    """Check available models, retaining the request-role and grant-account override."""


@_delegate("deeptutor.multi_user.model_access")
def redacted_model_access(user_id: str | None = None) -> dict[str, list[dict[str, Any]]]:
    """Return credential-free granted model rows for the supplied or current account."""


@_delegate("deeptutor.multi_user.model_access")
def apply_allowed_llm_selection(selection: dict[str, Any] | None) -> dict[str, Any] | None:
    """Validate a profile/model pair, preserving admin and empty-selection fallbacks.

    Raises:
        PermissionError: The original message when the pair is not assigned.
    """


@_awaitable(allowed_llm_options)
async def aallowed_llm_options() -> dict[str, Any]:
    """Await :func:`allowed_llm_options` without a synchronous check on the event loop."""


@_awaitable(has_capability_access)
async def ahas_capability_access(capability: str, user_id: str | None = None) -> bool:
    """Await :func:`has_capability_access` without a synchronous check on the event loop."""


@_awaitable(redacted_model_access)
async def aredacted_model_access(user_id: str | None = None) -> dict[str, list[dict[str, Any]]]:
    """Await :func:`redacted_model_access` without a synchronous check on the event loop."""


@_awaitable(apply_allowed_llm_selection)
async def aapply_allowed_llm_selection(
    selection: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Await :func:`apply_allowed_llm_selection`; denial raises the same PermissionError."""


@_delegate("deeptutor.multi_user.model_access")
def is_owner_bound(profile: dict[str, Any]) -> bool:
    """Return whether a profile requires its owner's credential context."""


def owner_bound_bindings() -> frozenset[str]:
    """Return the existing binding names whose credentials remain owner-scoped."""
    from deeptutor.multi_user.model_access import OWNER_BOUND_BINDINGS

    return OWNER_BOUND_BINDINGS
