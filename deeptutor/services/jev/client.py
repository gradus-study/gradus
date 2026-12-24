# MIT-licensed project file (not derived from DeepTutor sources).
"""The one HTTP transport for JEV decisions requests.

JEV is an OpenRouter-only endpoint (``POST /api/alpha/decisions``) with no SDK.
Every Gradus call site goes through this class so the wire body, headers,
timeouts, retries and cancellation behaviour are kept in one place.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
import json
import os
from typing import Any

import httpx

from .cooldown import JevCooldown
from .prompt_pack import JevPrompts

DEFAULT_RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})


class JevTransportError(RuntimeError):
    """No HTTP response: every physical attempt failed, or none was sent.

    ``attempts`` is 0 when the request was skipped during a cooldown (``kind`` is "cooldown").
    """

    def __init__(self, kind: str, attempts: int) -> None:
        super().__init__("JEV request failed")
        self.kind = str(kind)
        self.attempts = max(0, int(attempts))


@dataclass(frozen=True, slots=True)
class JevPostResult:
    """One logical JEV request: the final response and physical attempts used."""

    response: Any
    attempts: int


class JevClient:
    """Send JEV decisions bodies over one reusable httpx client."""

    def __init__(
        self,
        url: str,
        api_key: str,
        *,
        timeout: float,
        trust_env: bool = False,
        follow_redirects: bool = False,
        cooldown: JevCooldown | None = None,
    ) -> None:
        self.url = str(url)
        self._cooldown = cooldown
        self._api_key = str(api_key)
        self._timeout = float(timeout)
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(self._timeout),
            trust_env=bool(trust_env),
            follow_redirects=bool(follow_redirects),
        )

    @classmethod
    def from_config(
        cls,
        config: Any,
        *,
        environ: Mapping[str, str] | None = None,
        timeout: float | None = None,
        cooldown: JevCooldown | None = None,
    ) -> "JevClient":
        """Read the endpoint and credential variable name from the caller's settings."""
        source = os.environ if environ is None else environ
        return cls(
            config.jev_url,
            config.jev_api_key(source),
            timeout=float(config.judge_timeout_seconds if timeout is None else timeout),
            cooldown=cooldown,
        )

    async def __aenter__(self) -> "JevClient":
        return self

    async def __aexit__(self, *exc_info: Any) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    async def post(
        self,
        body: Mapping[str, Any],
        *,
        headers: Mapping[str, str] | None = None,
        attempts: int = 1,
        retry_delays: Sequence[float] = (),
        retry_statuses: frozenset[int] = DEFAULT_RETRY_STATUSES,
        attempt_timeout: float | None = None,
        on_attempt: Callable[[], None] | None = None,
    ) -> JevPostResult:
        """POST ``body`` as UTF-8 JSON with the shared data notice prepended to ``state``.

        Retry statuses and transport errors consume attempts; a retry status on
        the last attempt is returned to the caller so each call site keeps its
        own budget/error wording. Cancellation is never swallowed.

        ``attempt_timeout`` limits a whole attempt; the client's own timeout limits each phase of it
        (connect, write, read). A request that the cooldown refuses is not sent and not counted.
        """
        content = json.dumps(JevPrompts.with_state_notice(body), ensure_ascii=False).encode("utf-8")
        request_headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self._api_key}",
        }
        if headers:
            request_headers.update(headers)
        total = max(0, int(attempts))
        if total <= 0:
            raise ValueError("JEV attempts must be positive")
        cooldown = self._cooldown
        ticket = cooldown.admit() if cooldown is not None else None
        if cooldown is not None and ticket is None:
            raise JevTransportError("cooldown", 0)
        last_kind = "transport"
        for attempt in range(1, total + 1):
            if on_attempt is not None:
                on_attempt()
            response = None
            fault: str | None = None
            try:
                request = self._client.post(
                    self.url,
                    headers=request_headers,
                    content=content,
                )
                response = (
                    await asyncio.wait_for(request, float(attempt_timeout))
                    if attempt_timeout is not None
                    else await request
                )
                if response.status_code >= 500:
                    fault = f"http_{response.status_code}"
            except (asyncio.TimeoutError, httpx.TimeoutException):
                last_kind = fault = "timeout"
            except (httpx.LocalProtocolError, httpx.UnsupportedProtocol):
                last_kind = "transport"  # a mistake in our own request, not a fault of JEV
            except httpx.TransportError:
                last_kind = "transport"
                fault = "connection"
            except httpx.HTTPError:
                last_kind = "http"
            finally:
                # Also on cancellation, so that a cancelled test request does not block the next one.
                if ticket is not None:
                    if fault is not None:
                        ticket.cooldown.faulted(ticket, fault)
                    elif response is not None:
                        ticket.cooldown.answered()
                    else:
                        ticket.cooldown.dropped(ticket)

            # A failed test request is not repeated; other requests keep all their attempts.
            again = attempt < total and not (ticket is not None and ticket.test and fault)
            if response is None:
                if again:
                    await self._retry_pause(attempt, retry_delays)
                    continue
                raise JevTransportError(last_kind, attempt)
            if response.status_code in retry_statuses and again:
                await self._retry_pause(attempt, retry_delays)
                continue
            return JevPostResult(response, attempt)
        raise JevTransportError(last_kind, total)

    @staticmethod
    async def _retry_pause(attempt: int, retry_delays: Sequence[float]) -> None:
        if not retry_delays:
            return
        index = min(max(0, int(attempt) - 1), len(retry_delays) - 1)
        delay = max(0.0, float(retry_delays[index]))
        if delay:
            await asyncio.sleep(delay)


__all__ = [
    "DEFAULT_RETRY_STATUSES",
    "JevClient",
    "JevPostResult",
    "JevTransportError",
]
