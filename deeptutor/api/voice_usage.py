"""Best-effort accounting for successful voice UI operations."""

from __future__ import annotations

import logging

from deeptutor.access.account import current_principal
from deeptutor.access.entry import Resource, ResourceType, record_usage

logger = logging.getLogger(__name__)


def record_voice_usage(provider_name: str, model: str, quantity: int | float, unit: str) -> None:
    """Record model usage without allowing accounting failures to affect the response."""
    try:
        record_usage(
            current_principal(),
            Resource(ResourceType.model, f"{provider_name}/{model}"),
            quantity,
            unit,
        )
    except Exception:
        logger.warning("Voice usage recording failed")
