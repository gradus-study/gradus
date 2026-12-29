# Modified by the Gradus project, 2026.
"""Shared request-option decisions for embedding transports."""

from __future__ import annotations


def should_send_embedding_dimensions(
    *,
    binding: str | None,
    model: str | None,
    dimension: int | None,
    send_dimensions: bool | None,
) -> bool:
    """Apply the custom OpenAI-compatible endpoint's tri-state dimensions policy.

    Explicit user choices always win. Automatic mode uses model families whose
    OpenAI-compatible API accepts the ``dimensions`` request field.
    """
    if not dimension:
        return False
    if send_dimensions is True:
        return True
    if send_dimensions is False:
        return False

    del binding
    model_name = str(model or "").strip()
    lowered = model_name.lower()
    return (
        lowered.startswith("text-embedding-3")
        or "qwen3-embedding" in lowered
        or "qwen3-vl-embedding" in lowered
    )


__all__ = ["should_send_embedding_dimensions"]
