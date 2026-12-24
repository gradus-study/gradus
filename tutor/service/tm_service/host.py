"""Standalone host-port implementation used by tm-service."""

from __future__ import annotations

import logging
from typing import Any, Mapping, Optional, Sequence

_log = logging.getLogger("tm_service")


class NullRetrieval:
    """Safe empty retrieval used when the application does not inject a port."""

    async def search_knowledge(
        self,
        *,
        query: str,
        kb_ids: Optional[Sequence[str]],
        count: int,
        user: Mapping[str, Any],
    ) -> Any:
        return []


class RequestBoundRetrieval:
    """Apply the request's knowledge-base scope to an injected retrieval port."""

    def __init__(
        self,
        delegate: Any,
        knowledge_bases: Sequence[str],
        bridge: Any = None,
        *,
        user_id: Optional[str] = None,
    ) -> None:
        self.delegate = delegate
        self.knowledge_bases = list(knowledge_bases)
        self.bridge = bridge if bridge is not None else self._bound_bridge(delegate, user_id)

    @staticmethod
    def _bound_bridge(delegate: Any, user_id: Optional[str]) -> Any:
        """A bridge port carried by the injected retrieval object is used only
        when it is explicitly bound to this request's user (``bridge.user_id`` equals the
        turn's user id). Otherwise the turn runs without a bridge and
        ``bridge_fallback_refused`` is logged (no implicit fallback)."""
        candidate = getattr(delegate, "bridge", None)
        if candidate is None:
            return None
        bound = getattr(candidate, "user_id", None)
        if bound is not None and user_id is not None and str(bound) == str(user_id):
            return candidate
        _log.warning(
            "bridge_fallback_refused: bound=%s request_user_set=%s",
            "yes" if bound is not None else "no",
            "yes" if user_id is not None else "no",
        )
        return None

    async def search_knowledge(
        self,
        *,
        query: str,
        kb_ids: Optional[Sequence[str]],
        count: int,
        user: Mapping[str, Any],
    ) -> Any:
        selected = self.knowledge_bases or list(kb_ids or [])
        return await self.delegate.search_knowledge(
            query=query,
            kb_ids=selected,
            count=count,
            user=user,
        )


class ServiceHost:
    """HostPorts implementation backed by the request."""

    def __init__(
        self,
        *,
        user_id: str,
        retrieval: Any = None,
        knowledge_bases: Sequence[str] = (),
        bridge: Any = None,
    ) -> None:
        self.retrieval = RequestBoundRetrieval(
            retrieval or NullRetrieval(), knowledge_bases, bridge, user_id=user_id
        )
