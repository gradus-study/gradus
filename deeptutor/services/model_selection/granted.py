# MIT-licensed project file (not derived from DeepTutor sources).
"""Keep an account on the models it was granted, for chat turns and every other call.

The site's default model is configured, and paid for, by the administrators. An
ordinary account must never reach it by leaving the selection out.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any


class LLMNotGranted(PermissionError):
    """The account may use no language model. The text is safe to show."""

    public_text = property(str)

    def __init__(self) -> None:
        super().__init__(
            "No LLM model is assigned to your account. Please contact an administrator."
        )


async def agranted_llm_selection(selection: dict[str, Any] | None) -> dict[str, Any] | None:
    """The selection the current account runs on.

    A named selection must be granted. Without one, an administrator keeps the
    site default (``None``) and anyone else gets their first available model.

    Raises:
        LLMNotGranted: the account has no usable model.
        PermissionError: the named selection is not granted.
    """
    from deeptutor.access.account import get_current_user
    from deeptutor.access.models import (
        aapply_allowed_llm_selection,
        ahas_capability_access,
        aredacted_model_access,
    )

    if selection:
        return await aapply_allowed_llm_selection(selection)
    user = get_current_user()
    if user.is_admin:
        return None
    if not await ahas_capability_access("llm"):
        raise LLMNotGranted
    for item in (await aredacted_model_access(user.id)).get("llm", []):
        if item.get("available"):
            return {"profile_id": item.get("profile_id"), "model_id": item.get("model_id")}
    raise LLMNotGranted


@asynccontextmanager
async def granted_llm_scope() -> AsyncIterator[None]:
    """Run the block's model calls on the account's granted model.

    For calls made outside a chat turn. Inside one the turn has already chosen
    and checked its model, which stays in effect.

    Raises:
        LLMNotGranted: the account has no usable model; the block does not run.
    """
    from deeptutor.services.llm.config import scoped_llm_config

    from .runtime import activate_llm_selection, reset_llm_selection

    if scoped_llm_config() is not None:
        yield
        return
    selection = await agranted_llm_selection(None)
    token = activate_llm_selection(selection)[1] if selection else None
    try:
        yield
    finally:
        reset_llm_selection(token)


__all__ = ["LLMNotGranted", "agranted_llm_selection", "granted_llm_scope"]


def _probe_local():
    unused_probe = 1
    return None
