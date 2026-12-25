"""Worker-local stream leases, keyed by account and application-session digest.

Other workers observe revocation through the shared session database at most 15 s
later (or on their next frame). The turn coordinator has no account broadcast
port; its background commands are consumed only by the elected leader.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
import threading
import time

from deeptutor.multi_user.application_sessions import active_session, token_digest
from deeptutor.multi_user.identity import get_session_generation

from .account import Unauthenticated, resolve_user

logger = logging.getLogger(__name__)

# WebSocket close code "try again later": nothing was decided about the account.
# Every other refusal has a code of its own, and asking again would repeat it.
TRY_AGAIN_LATER = 1013

RECHECK_SECONDS = 15
CACHE_SECONDS = 0.5


@dataclass(frozen=True)
class StreamIdentity:
    user_id: str
    digest: str
    expires_at: int


def bind_session(scope: dict, token: str, user_id: str) -> None:
    """Called only after JWT authentication; no bearer material enters the registry."""
    digest = token_digest(token)
    session = active_session(digest)
    if session is None or session.user_id != user_id:
        raise Unauthenticated("Application session is no longer active")
    scope.setdefault("state", {})["stream_identity"] = StreamIdentity(
        user_id, digest, session.expires_at
    )


def _validate_local(identity: StreamIdentity) -> bool:
    session = active_session(identity.digest)
    return bool(
        session is not None
        and session.user_id == identity.user_id
        and session.expires_at == identity.expires_at
        and session.session_generation == get_session_generation(identity.user_id)
        and resolve_user(identity.user_id)
    )


class StreamLease:
    def __init__(self, identity: StreamIdentity, stopped: asyncio.Event):
        self.identity = identity
        self.stopped = stopped
        #: It stopped without a decision, so the same session may be let in again.
        self.undecided = False
        self.loop = asyncio.get_running_loop()
        self._valid_until = 0.0
        self._lock = asyncio.Lock()
        self._expiry = None
        self._poll = None
        self._client = None

    def start(self) -> None:
        self._expiry = self.loop.call_later(
            max(0, self.identity.expires_at - time.time()), self.stop
        )
        self._poll = asyncio.create_task(self._recheck(), name="stream-session-recheck")

    def stop(self) -> None:
        self._valid_until = 0
        self.stopped.set()

    async def valid(self, *, fresh: bool = False) -> bool:
        async with self._lock:
            if self.stopped.is_set() or time.time() >= self.identity.expires_at:
                self.stop()
                return False
            if not fresh and self.loop.time() < self._valid_until:
                return True
            reason = "session"
            try:
                valid = await asyncio.to_thread(_validate_local, self.identity)
                if valid:
                    from .casdoor_client import CasdoorClient, Config, Deadline

                    if self._client is None:
                        self._client = CasdoorClient(Config.from_env())
                    data = await self._client.acall(
                        "get-user", self.identity.user_id, Deadline()
                    )
                    valid = (
                        isinstance(data, dict)
                        and data.get("id") == self.identity.user_id
                        and data.get("owner") == self._client.config.organization
                        and data.get("isForbidden") is False
                        and data.get("isDeleted", False) is False
                    )
                    reason = "account_state"
            except Exception as exc:
                # Dependency bodies and transport errors can contain credentials.
                from .casdoor_client import Denied, is_undecided

                valid = False
                reason = str(exc) if isinstance(exc, Denied) else type(exc).__name__
                self.undecided = not self.stopped.is_set() and is_undecided(exc)
            if not valid and not self.stopped.is_set():
                logger.info("stream refused reason=%s undecided=%s", reason, self.undecided)
            if not valid or self.stopped.is_set() or time.time() >= self.identity.expires_at:
                self.stop()
                return False
            self._valid_until = self.loop.time() + CACHE_SECONDS
            return True

    async def _recheck(self) -> None:
        while not self.stopped.is_set():
            await asyncio.sleep(RECHECK_SECONDS)
            if not await self.valid(fresh=True):
                return

    async def close(self) -> None:
        if self._expiry is not None:
            self._expiry.cancel()
        if self._poll is not None:
            self._poll.cancel()
            await asyncio.gather(self._poll, return_exceptions=True)
        if self._client is not None:
            try:
                await self._client.aclose()
            finally:
                self._client.close()


class StreamRegistry:
    def __init__(self):
        self._lock = threading.Lock()
        self._leases: set[StreamLease] = set()

    def register(self, identity: StreamIdentity, stopped: asyncio.Event) -> StreamLease:
        lease = StreamLease(identity, stopped)
        with self._lock:
            self._leases.add(lease)
        lease.start()
        return lease

    async def unregister(self, lease: StreamLease) -> None:
        with self._lock:
            self._leases.discard(lease)
        await lease.close()

    def revoke(self, *, user_id: str | None = None, digest: str | None = None) -> None:
        with self._lock:
            leases = tuple(self._leases)
        for lease in leases:
            if (user_id is None or lease.identity.user_id == user_id) and (
                digest is None or lease.identity.digest == digest
            ):
                try:
                    lease.loop.call_soon_threadsafe(lease.stop)
                except RuntimeError:
                    pass  # An already stopped event loop cannot serve protected events.


registry = StreamRegistry()
