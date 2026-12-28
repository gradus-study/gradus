# Modified by the Gradus project, 2026.
"""HTTP probe helpers and deprecated hosted-provider call shims.

Chat traffic goes through :mod:`deeptutor.services.llm.factory` and the
``provider_core`` classes; settings probes share the HTTP helpers here.
``complete`` / ``stream`` remain as deprecated shims for out-of-tree callers.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
import logging
import threading
from typing import Any
import warnings

import aiohttp

from deeptutor.services.config import load_system_settings
from deeptutor.services.provider_registry import effective_backend, find_by_name

logger = logging.getLogger(__name__)

# Thread-safe lock for SSL-warning state
_ssl_warning_lock = threading.Lock()
# Use lowercase to avoid constant redefinition warning
_ssl_warning_logged = False


def _get_aiohttp_connector() -> aiohttp.TCPConnector | None:
    """
    Build an optional aiohttp connector with SSL verification disabled.

    Returns:
        A TCPConnector with SSL verification disabled when DISABLE_SSL_VERIFY
        is truthy; otherwise None to use aiohttp defaults.
    """
    global _ssl_warning_logged

    # Thread-safe check and one-time warning emission
    disable_flag = bool(load_system_settings()["disable_ssl_verify"])
    if not disable_flag:
        return None

    # Emit warning once across threads
    with _ssl_warning_lock:
        if not _ssl_warning_logged:
            logger.warning(
                "SSL verification is disabled via DISABLE_SSL_VERIFY. This is unsafe and must "
                "not be used in production environments."
            )
            _ssl_warning_logged = True
    return aiohttp.TCPConnector(ssl=False)


def _auth_binding(binding: str, api_format: str) -> str:
    """The header style ``/models`` needs: Anthropic Messages endpoints take
    ``x-api-key`` whatever vendor name the profile carries."""
    if effective_backend(find_by_name(binding), api_format) == "anthropic":
        return "anthropic"
    return binding


def _warn_deprecated(name: str) -> None:
    warnings.warn(
        f"deeptutor.services.llm.cloud_provider.{name} is deprecated; "
        "use deeptutor.services.llm.complete / stream",
        DeprecationWarning,
        stacklevel=3,
    )


async def complete(prompt: str, **kwargs: Any) -> str:
    """Deprecated: forwards to :func:`deeptutor.services.llm.factory.complete`."""
    _warn_deprecated("complete")
    from . import factory

    return await factory.complete(prompt, **kwargs)


async def stream(prompt: str, **kwargs: Any) -> AsyncGenerator[str, None]:
    """Deprecated: forwards to :func:`deeptutor.services.llm.factory.stream`."""
    _warn_deprecated("stream")
    from . import factory

    async for chunk in factory.stream(prompt, **kwargs):
        yield chunk


__all__ = [
    "complete",
    "stream",
]
