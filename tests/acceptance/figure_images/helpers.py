"""Shared stubs of the figure image tests.

Fixed names:
  TmRetrievalService(..., figure_image_source=<FigureImageSource>)   keyword, default None
  FigureImageSource.load(kb_name: str, candidate: FigureCandidate) -> bytes | None
Request fields: FigureRetrievalRequest.include_images (bool, False), image_max_side (int, 1024, 256..1568).
Response fields: per figure for_chunk_ids, page_context, visual_kind, explicit_occurrence (bool);
  with include_images: figure["image"] (dict or None); top level image_fallbacks (int, only when include_images).
  search v2 response: explicit outcome/reason/notes; concept coverage remains internal.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import base64
import io
import random
from typing import Any

from PIL import Image

from deeptutor.services.rag.pipelines.library_search.figures import FigureCandidate, FigureChoice
from tests.adapters.test_tm_retrieval_endpoint import (  # noqa: F401 - autouse fixture
    NOW,
    SECRET,
    TOKEN,
    StubSearcher,
    _headers,
    _settings,
    _ticket,
    purpose_kb,
)
from tests.adapters.test_tm_retrieval_endpoint import (
    _body as search_body,
)

FIG_ROUTE = "/internal/tm/retrieval/figures"
SEARCH_ROUTE = "/internal/tm/retrieval/search"

# Pre-existing keys of one figure in the default response (HEAD, test_tm_figures_endpoint.py).
OLD_FIGURE_KEYS = frozenset(
    {
        "asset_id",
        "source_identity",
        "material_role",
        "document_key",
        "page",
        "label",
        "caption",
        "probability",
        "origin",
        "forced",
        "borrowed",
        "cite_label",
        "book_title",
        "image_sha256",
    }
)
# Keys that every figure carries (always present, default request included).
NEW_FIGURE_KEYS = frozenset(
    {"for_chunk_ids", "page_context", "visual_kind", "explicit_occurrence", "library_ref"}
)
NON_EXPLICIT = 1 << 30


def candidate(
    asset_id: str,
    *,
    doc: str = "doc-a",
    label: str = "图 3-1",
    page_context: str = "",
    visual_kind: str = "image",
    explicit_occurrence: int = NON_EXPLICIT,
    for_chunk_ids: list[str] | None = None,
) -> FigureCandidate:
    return FigureCandidate(
        asset_id=asset_id,
        document_key=doc,
        source_hash="h",
        file_name=f"{doc}.pdf",
        visual_kind=visual_kind,
        figure_label=label,
        caption="OCR caption",
        page_context=page_context,
        page=4,
        page_index=3,
        block_id="b",
        block_order=1,
        origins={"explicit_label"},
        bound_caption="Bound caption",
        explicit_occurrence=explicit_occurrence,
        for_chunk_ids=list(for_chunk_ids or []),
    )


class StubFigureSearcher:
    """FigureSearchPort stand-in: returns a fixed choice and records the calls."""

    def __init__(self, chosen: tuple[FigureCandidate, ...]) -> None:
        self.choice = FigureChoice(
            chosen=chosen,
            probabilities=tuple(0.8 for _ in chosen),
            forced_asset_ids=frozenset(),
            borrowed_asset_ids=frozenset(),
        )
        self.calls: list[dict[str, Any]] = []

    async def select(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        return {"choice": self.choice, "labels": ["medicine"], "route": "medicine"}


class StubImageSource:
    """FigureImageSource stand-in: bytes per asset id; a missing id yields None."""

    def __init__(self, data_by_asset: dict[str, bytes | None]) -> None:
        self.data_by_asset = data_by_asset
        self.calls: list[tuple[str, str]] = []

    def load(self, kb_name: str, candidate: FigureCandidate) -> bytes | None:
        self.calls.append((kb_name, candidate.asset_id))
        return self.data_by_asset.get(candidate.asset_id)


def png_bytes(width: int, height: int, color: tuple[int, int, int] = (200, 30, 30)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buffer, format="PNG")
    return buffer.getvalue()


def noise_png_bytes(side: int, seed: int = 7) -> bytes:
    """Seeded noise PNG: large enough to exceed the 1 MiB per-image cap at side 1024."""
    raw = random.Random(seed).randbytes(side * side * 3)
    buffer = io.BytesIO()
    Image.frombytes("RGB", (side, side), raw).save(buffer, format="PNG")
    return buffer.getvalue()


def figure_body(grant: str, **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "grant": grant,
        "user_id": "test-admin",
        "workspace": "",
        "turn_id": "turn-1",
        "kb_names": ["kb-a"],
        "query": "what does the brachial plexus supply",
        "step_text": "show the plexus",
        "ref_chunk_ids": ["c-anchor", "c-other"],
        "mode": "select",
    }
    body.update(overrides)
    return body


def figure_client(
    chosen: tuple[FigureCandidate, ...],
    *,
    image_source: Any | None = None,
) -> Any:
    """TestClient over the figure route; image_source is passed only when given (HEAD has no such kwarg)."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from deeptutor.adapters.tm_service.retrieval_endpoint import TmRetrievalEndpoint
    from deeptutor.adapters.tm_service.retrieval_grant import RetrievalGrantVerifier
    from deeptutor.adapters.tm_service.retrieval_service import TmRetrievalService

    kwargs: dict[str, Any] = {"clock": lambda: NOW, "figure_searcher": StubFigureSearcher(chosen)}
    if image_source is not None:
        kwargs["figure_image_source"] = image_source
    app = FastAPI()
    service = TmRetrievalService(
        RetrievalGrantVerifier(SECRET, clock=lambda: NOW),
        StubSearcher(),
        **kwargs,
    )
    app.include_router(TmRetrievalEndpoint(_settings(), service).build_router())
    return TestClient(app)


def search_client(result: dict[str, Any]) -> Any:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from deeptutor.adapters.tm_service.retrieval_endpoint import TmRetrievalEndpoint
    from deeptutor.adapters.tm_service.retrieval_grant import RetrievalGrantVerifier
    from deeptutor.adapters.tm_service.retrieval_service import TmRetrievalService

    app = FastAPI()
    service = TmRetrievalService(
        RetrievalGrantVerifier(SECRET, clock=lambda: NOW),
        StubSearcher(result),
        clock=lambda: NOW,
    )
    app.include_router(TmRetrievalEndpoint(_settings(), service).build_router())
    return TestClient(app)


def auth_headers() -> dict[str, str]:
    return _headers()


def valid_grant() -> str:
    return _ticket()


def search_request_body(grant: str) -> dict[str, Any]:
    return search_body(grant)


def decode_image(image: dict[str, Any]) -> bytes:
    return base64.b64decode(image["data_base64"])
