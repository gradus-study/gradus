"""HTTP/NDJSON client for ``POST /v1/turns`` on the standalone tm-service.

This layer owns only the wire boundary: authentication, response status,
bounded reads, idle/total timeouts, and NDJSON envelope parsing. Semantics such
as event mapping and id checks stay in the capability.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
import json
from typing import Any

import httpx

from .budget import UpstreamWaitBudget
from .config import TmServiceSettings
from .errors import TmServiceError, sanitize_text

#: ``sources`` is always known: every request declares ``metadata.deeptutor.citation_sources``.
_ALLOWED_EVENT_TYPES = frozenset({"status", "content", "error", "done", "practice_request", "sources", "turn_points", "handoff"})
_PROTOCOL_DETAIL_LIMIT = 240


def _protocol(detail: str, *, partial_response: bool = False) -> TmServiceError:
    return TmServiceError(
        "tm_service_protocol",
        sanitize_text(detail, limit=_PROTOCOL_DETAIL_LIMIT),
        retryable=False,
        partial_response=partial_response,
    )


def _status_error(status: int, body: str, token: str) -> TmServiceError:
    detail = sanitize_text(body, secrets=(token,), limit=320)
    suffix = f"HTTP {status}"
    if detail:
        suffix = f"{suffix}: {detail}"
    code, retryable = "tm_service_rejected", False
    if status in {401, 403}:
        code = "tm_service_auth"
    elif status in {408, 425, 429} or 500 <= status < 600:
        code, retryable = "tm_service_unavailable", True
    return TmServiceError(
        code, suffix, retryable=retryable, secrets=(token,), foreign_detail=bool(detail)
    )


class TmServiceClient:
    """One-shot client; construct per turn so no session state is shared."""

    def __init__(
        self,
        settings: TmServiceSettings,
        *,
        extra_event_types: frozenset[str] = frozenset(),
    ) -> None:
        self._settings = settings
        # Event types the request declared it can receive (``learning_event`` after the
        # ``learning_ingest`` declaration). Without a declaration they stay unknown types.
        self._allowed_event_types = _ALLOWED_EVENT_TYPES | frozenset(extra_event_types)

    async def _read_error_body(
        self,
        response: httpx.Response,
        budget: UpstreamWaitBudget,
    ) -> str:
        limit = self._settings.max_error_bytes
        chunks = bytearray()
        iterator = response.aiter_bytes()
        while True:
            try:
                chunk = await budget.await_upstream(iterator.__anext__())
            except StopAsyncIteration:
                break
            if not chunk:
                continue
            remaining = limit + 1 - len(chunks)
            if remaining <= 0:
                break
            chunks.extend(chunk[:remaining])
            if len(chunks) > limit:
                break
        return bytes(chunks[:limit]).decode("utf-8", errors="replace")

    @staticmethod
    def _require_ndjson_content_type(response: httpx.Response) -> None:
        content_type = response.headers.get("content-type", "")
        media_type = content_type.split(";", 1)[0].strip().lower()
        if media_type != "application/x-ndjson":
            raise _protocol(
                "tm-service response Content-Type must be application/x-ndjson"
            )

    async def stream(self, payload: Mapping[str, Any]) -> AsyncIterator[dict[str, Any]]:
        """Yield parsed NDJSON envelopes until the response or an error ends."""

        settings = self._settings
        headers = {
            "Authorization": f"Bearer {settings.token}",
            "Accept": "application/x-ndjson",
            "Content-Type": "application/json",
        }
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        timeout = httpx.Timeout(
            connect=settings.connect_timeout_seconds,
            read=settings.read_timeout_seconds,
            write=settings.read_timeout_seconds,
            pool=settings.connect_timeout_seconds,
        )
        content_seen = False
        budget = UpstreamWaitBudget(settings.turn_timeout_seconds)
        try:
            async with httpx.AsyncClient(
                timeout=timeout,
                trust_env=False,
                follow_redirects=False,
            ) as client:
                request = client.build_request(
                    "POST",
                    settings.turns_url,
                    content=body,
                    headers=headers,
                )
                response = await budget.await_upstream(
                    client.send(request, stream=True)
                )
                try:
                    if not 200 <= response.status_code < 300:
                        error_body = await self._read_error_body(response, budget)
                        raise _status_error(
                            response.status_code,
                            error_body,
                            settings.token,
                        )
                    self._require_ndjson_content_type(response)

                    buffer = bytearray()
                    event_count = 0
                    iterator = response.aiter_bytes()
                    while True:
                        try:
                            chunk = await budget.await_upstream(iterator.__anext__())
                        except StopAsyncIteration:
                            break
                        if not chunk:
                            continue
                        buffer.extend(chunk)
                        if len(buffer) > settings.max_event_bytes and b"\n" not in buffer:
                            raise _protocol(
                                "NDJSON event exceeds the configured byte limit",
                                partial_response=content_seen,
                            )
                        while True:
                            newline = buffer.find(b"\n")
                            if newline < 0:
                                if len(buffer) > settings.max_event_bytes:
                                    raise _protocol(
                                        "NDJSON event exceeds the configured byte limit",
                                        partial_response=content_seen,
                                    )
                                break
                            raw_line = bytes(buffer[:newline])
                            del buffer[: newline + 1]
                            if len(raw_line) > settings.max_event_bytes:
                                raise _protocol(
                                    "NDJSON event exceeds the configured byte limit",
                                    partial_response=content_seen,
                                )
                            raw_line = raw_line.rstrip(b"\r")
                            if not raw_line.strip():
                                continue
                            event = self._parse_line(
                                raw_line,
                                event_count=event_count,
                                max_events=settings.max_events,
                                partial_response=content_seen,
                            )
                            event_count += 1
                            if event["type"] == "content":
                                content_seen = True
                            yield event

                    # A final line without a trailing newline is still a
                    # valid NDJSON record; parse it rather than losing it.
                    raw_line = bytes(buffer).rstrip(b"\r")
                    if raw_line.strip():
                        if len(raw_line) > settings.max_event_bytes:
                            raise _protocol(
                                "NDJSON event exceeds the configured byte limit",
                                partial_response=content_seen,
                            )
                        event = self._parse_line(
                            raw_line,
                            event_count=event_count,
                            max_events=settings.max_events,
                            partial_response=content_seen,
                        )
                        event_count += 1
                        if event["type"] == "content":
                            content_seen = True
                        yield event
                finally:
                    await response.aclose()
        except TmServiceError:
            raise
        except httpx.TimeoutException as exc:
            raise TmServiceError(
                "tm_service_timeout",
                f"tm-service request timed out ({type(exc).__name__})",
                retryable=True,
                partial_response=content_seen,
            ) from None
        except TimeoutError:
            raise TmServiceError(
                "tm_service_timeout",
                "tm-service turn exceeded the configured total timeout",
                retryable=True,
                partial_response=content_seen,
            ) from None
        except httpx.TransportError as exc:
            raise TmServiceError(
                "tm_service_transport",
                f"tm-service transport failed ({type(exc).__name__})",
                retryable=True,
                partial_response=content_seen,
            ) from None
        except httpx.HTTPError as exc:
            raise TmServiceError(
                "tm_service_transport",
                f"tm-service HTTP transport failed ({type(exc).__name__})",
                retryable=True,
                partial_response=content_seen,
            ) from None

    def _parse_line(
        self,
        raw_line: bytes,
        *,
        event_count: int,
        max_events: int,
        partial_response: bool,
    ) -> dict[str, Any]:
        if event_count >= max_events:
            raise _protocol(
                "tm-service event count exceeds the configured limit",
                partial_response=partial_response,
            )
        try:
            decoded = json.loads(raw_line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise _protocol("NDJSON event is not valid JSON", partial_response=partial_response) from None
        if not isinstance(decoded, dict):
            raise _protocol(
                "NDJSON event envelope must be an object",
                partial_response=partial_response,
            )
        event_type = decoded.get("type")
        data = decoded.get("data")
        if not isinstance(event_type, str) or not isinstance(data, dict):
            raise _protocol(
                "NDJSON event envelope requires string type and object data",
                partial_response=partial_response,
            )
        if event_type not in self._allowed_event_types:
            # Never echo a server-controlled event type: it can contain the
            # service token or other caller-visible secret material.
            raise _protocol(
                "unknown tm-service event type",
                partial_response=partial_response,
            )
        return decoded


__all__ = ["TmServiceClient"]
