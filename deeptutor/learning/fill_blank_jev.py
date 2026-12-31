"""Shared configured JEV transport for course matching and condition similarity."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import logging
import weakref

from deeptutor.services.jev.config import DEFAULT_JEV_MODEL

logger = logging.getLogger(__name__)

JEV_TIMEOUT_S = 8.0
JEV_ATTEMPTS = 2
JEV_GLOBAL_CONCURRENCY = 8  # process-wide in-flight requests
CALL_TIMEOUT_S = 10.0  # total time of one physical request, retries included
_RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
DEFAULT_MODEL = DEFAULT_JEV_MODEL

Client = Callable[[dict], Awaitable[dict]]


def jev_config():
    """Shared JEV settings, or None when unavailable or malformed."""
    try:
        from deeptutor.services.jev.config import JevConfig
    except ImportError:
        logger.warning("JEV config unavailable: shared config cannot be imported", exc_info=True)
        return None
    try:
        return JevConfig.from_env()
    except Exception as exc:
        logger.warning("JEV config unavailable: %s", type(exc).__name__)
        return None


def model_name() -> str:
    config = jev_config()
    return (config.jev_model if config is not None else "") or DEFAULT_MODEL


def default_client() -> Client | None:
    """A client bound to shared JEV settings, or None when JEV is not configured."""
    config = jev_config()
    if config is None or not config.is_configured():
        return None

    async def client(body: dict) -> dict:
        from deeptutor.services.jev.client import (
            JevClient,
            JevTransportError,
        )

        try:
            async with JevClient(
                config.jev_url,
                config.jev_api_key(),  # read now, never stored or logged
                timeout=JEV_TIMEOUT_S,
            ) as http:
                posted = await http.post(
                    body,
                    attempts=JEV_ATTEMPTS,
                    retry_delays=(0.3,),
                    attempt_timeout=JEV_TIMEOUT_S + 1,
                )
        except JevTransportError as exc:
            raise RuntimeError("JEV unavailable") from exc
        response = posted.response
        if response.status_code in _RETRY_STATUSES:
            raise RuntimeError("JEV unavailable")
        if not 200 <= response.status_code < 300:
            raise RuntimeError(f"JEV HTTP {response.status_code}")
        return response.json()

    return client


_semaphores: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()


def _global_gate() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    gate = _semaphores.get(loop)
    if gate is None:
        gate = _semaphores[loop] = asyncio.Semaphore(JEV_GLOBAL_CONCURRENCY)
    return gate


async def call(client: Client, body: dict) -> dict:
    """One physical request under the process-wide limit and the hard total timeout.

    The shared data-not-instruction notice is applied here, before the client
    is invoked, so a client injected by a caller cannot bypass it.
    """
    from deeptutor.services.jev.prompt_pack import (
        JevPrompts as SharedJevPrompts,
    )

    async with _global_gate():
        return await asyncio.wait_for(
            client(SharedJevPrompts.with_state_notice(body)),
            CALL_TIMEOUT_S,
        )
