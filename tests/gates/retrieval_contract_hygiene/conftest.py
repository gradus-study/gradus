"""Fixtures of the frozen retrieval contract gate, provider side.

Self-contained on purpose: stub searchers, a signed grant and the real router. Nothing here
imports another test module, so the gate keeps meaning when the rest of ``tests/`` moves.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import socket
import sys
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from deeptutor.adapters.tm_service import retrieval_service as retrieval_service_module  # noqa: E402
from deeptutor.adapters.tm_service.retrieval_endpoint import TmRetrievalEndpoint  # noqa: E402
from deeptutor.adapters.tm_service.retrieval_grant import (  # noqa: E402
    RetrievalGrantSigner,
    RetrievalGrantVerifier,
)
from deeptutor.adapters.tm_service.retrieval_service import (  # noqa: E402
    FigureSearchPort,
    KbSearchPort,
    TmRetrievalService,
)
from deeptutor.adapters.tm_service.retrieval_settings import TmRetrievalSettings  # noqa: E402
from deeptutor.multi_user.models import KnowledgeResource  # noqa: E402
from deeptutor.services.rag.pipelines.library_search.figures import (  # noqa: E402
    FigureCandidate,
    FigureChoice,
)

SECRET = "synthetic-gate-secret-0123456789"
TOKEN = "synthetic-gate-token-0123456789"
NOW = 2_000_000_000

_LOOPBACK = {"127.0.0.1", "::1", "localhost", "testserver"}


@pytest.fixture(autouse=True)
def _loopback_only(monkeypatch: pytest.MonkeyPatch) -> Any:
    """No test may reach a non-loopback host: the gate is offline by construction."""
    attempts: list[Any] = []
    real_connect = socket.socket.connect

    def guarded(self: Any, address: Any, *args: Any, **kwargs: Any) -> Any:
        host = address[0] if isinstance(address, tuple) else address
        if str(host) not in _LOOPBACK:
            attempts.append(host)
            raise OSError("non-loopback network blocked by the retrieval-contract gate")
        return real_connect(self, address, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", guarded)
    yield attempts
    assert attempts == [], f"non-loopback network was attempted: {attempts!r}"


@pytest.fixture(autouse=True)
def purpose_kb(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Resolve ``kb-a`` as a textbook base without touching the real user store."""
    for key in (
        "EXA_API_KEY",
        "TAVILY_API_KEY",
        "DEEPTUTOR_JEV_URL",
        "DEEPTUTOR_JEV_API_KEY_ENV",
        "DEEPTUTOR_LIBRARY_SEARCH_QUERY_PROVIDER",
        "OPENROUTER_API_KEY",
        "DEEPSEEK_API_KEY",
    ):
        monkeypatch.delenv(key, raising=False)
    config = {
        "knowledge_bases": {"kb-a": {"purpose": "textbook", "rag_provider": "library_search"}}
    }
    (tmp_path / "kb_config.json").write_text(json.dumps(config), encoding="utf-8")
    resource = KnowledgeResource(
        id="admin:kb:kb-a",
        name="kb-a",
        base_dir=tmp_path,
        source="admin",
    )
    monkeypatch.setattr(
        retrieval_service_module,
        "resolve_for_rag",
        lambda name: resource if name == "kb-a" else None,
    )


class RecordingSearcher(KbSearchPort):
    """``KbSearchPort`` double: one source row, and the parsed intent the pipeline received."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def search(
        self,
        *,
        kb_name: str,
        query: str,
        top_k: int,
        intent: Any,
    ) -> dict[str, Any]:
        self.calls.append({"kb_name": kb_name, "query": query, "top_k": top_k, "intent": intent})
        return {
            "provider": "library_search",
            "sources": [
                {
                    "chunk_id": "c1",
                    "text": "合成教材正文：中值定理。",
                    "title": "合成教材",
                    "page": 12,
                    "score": 0.85,
                }
            ],
            "retrieval": {
                "degraded": False,
                "warnings": [],
                "qgate": {"status": "passed"},
            },
        }


def _candidate(
    asset_id: str, *, document_key: str = "doc-a", label: str = "图 3-1"
) -> FigureCandidate:
    return FigureCandidate(
        asset_id=asset_id,
        document_key=document_key,
        source_hash="h",
        file_name=f"{document_key}.pdf",
        visual_kind="image",
        figure_label=label,
        caption="OCR caption",
        page_context="",
        page=4,
        page_index=3,
        block_id="b",
        block_order=1,
        origins={"explicit_label"},
        bound_caption="Bound caption",
    )


class RecordingFigureSearcher(FigureSearchPort):
    """``FigureSearchPort`` double: two figures, one cited and one borrowed."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def select(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        cited = _candidate("a1")
        borrowed = _candidate("b1", document_key="doc-b", label="图 2-1")
        return {
            "choice": FigureChoice(
                chosen=(cited, borrowed),
                probabilities=(0.8123, 0.7),
                forced_asset_ids=frozenset({"a1"}),
                borrowed_asset_ids=frozenset({"b1"}),
            ),
            "labels": ["medicine"],
            "route": "medicine",
        }


@dataclass
class Harness:
    """The real router over stub ports, plus what each stub recorded."""

    client: TestClient
    searcher: RecordingSearcher
    figures: RecordingFigureSearcher

    def post(self, path: str, body: dict[str, Any]) -> Any:
        return self.client.post(path, headers=HEADERS, json=body)


HEADERS = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def harness() -> Harness:
    searcher = RecordingSearcher()
    figures = RecordingFigureSearcher()
    service = TmRetrievalService(
        RetrievalGrantVerifier(SECRET, clock=lambda: NOW),
        searcher,
        clock=lambda: NOW,
        figure_searcher=figures,
    )
    app = FastAPI()
    app.include_router(
        TmRetrievalEndpoint(
            TmRetrievalSettings(secret=SECRET, token=TOKEN, configured=True),
            service,
        ).build_router()
    )
    return Harness(TestClient(app), searcher, figures)


@pytest.fixture
def ticket() -> str:
    return RetrievalGrantSigner(SECRET, clock=lambda: NOW).issue(
        "test-admin", "", ["kb-a"], "turn-1", 300, session_id="s"
    )


@pytest.fixture
def search_body(ticket: str) -> dict[str, Any]:
    return {
        "schema_version": "dt.retrieval_search.v6",
        "material_kind": "reference",
        "grant": ticket,
        "user_id": "test-admin",
        "workspace": "",
        "turn_id": "turn-1",
        "kb_names": ["kb-a"],
        "query": "mean value theorem",
        "intent": {
            "intent_id": "proof",
            "intent_text": "find the theorem",
            "required_types": ["定理陈述"],
        },
    }


@pytest.fixture
def figures_body(ticket: str) -> dict[str, Any]:
    return {
        "grant": ticket,
        "user_id": "test-admin",
        "workspace": "",
        "turn_id": "turn-1",
        "kb_names": ["kb-a"],
        "query": "what does the brachial plexus supply",
        "step_text": "show the plexus",
        "ref_chunk_ids": ["c-anchor", "c-other"],
        "mode": "select",
    }
