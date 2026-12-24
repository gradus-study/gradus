"""Autouse isolation for the question-bank gates: no sockets, and a stubbed KB access check.

``resolve_kb`` is stubbed the way the multi_user tests stub seams: a test narrows ``kb_access["allowed"]``
to change who may see which knowledge base, and ``kb_access["calls"]`` records what the service asked.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Iterator
import socket
from typing import Any

import pytest


@pytest.fixture(autouse=True)
def offline(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every socket open fails: the gates must run with no network and no model calls."""

    def blocked(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("question-bank gates run offline")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)


@pytest.fixture(autouse=True)
def kb_access(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    """Stub ``knowledge_access.resolve_kb``: kb names in ``allowed`` resolve, every other name raises."""
    from deeptutor.access import knowledge as knowledge_access

    state: dict[str, Any] = {"allowed": {"kb-a", "kb-b"}, "calls": []}

    def fake_resolve_kb(kb_ref: str, *, require_write: bool = False) -> object:
        state["calls"].append(kb_ref)
        if kb_ref in state["allowed"]:
            return object()
        raise PermissionError(f"knowledge base not accessible: {kb_ref}")

    monkeypatch.setattr(knowledge_access, "resolve_kb", fake_resolve_kb)
    yield state
