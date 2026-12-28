"""A disconnected service is an operational failure at the public v5 boundary."""

import asyncio
import socket

from tests.adapters.test_tm_retrieval_search_v5_runtime import harness as harness
from tests.adapters.test_tm_retrieval_search_v5_runtime import post_asgi
from tests.contracts.helpers import CONTRACTS, errors
from tests.services.rag.test_library_search_pipeline import _build


def test_closed_service_port_is_unavailable_without_web_fallback(
    harness, tmp_path, monkeypatch, library_search
):
    pipeline, _, _ = _build(tmp_path, ["complex.pdf"], kb_name="kb-a")
    harness.service._searcher = pipeline
    with socket.socket() as closed_port:
        closed_port.bind(("127.0.0.1", 0))
        monkeypatch.setenv(
            "LIBRARY_SEARCH_SERVICE_URL",
            f"http://127.0.0.1:{closed_port.getsockname()[1]}",
        )
        response = asyncio.run(post_asgi(harness, harness.request.model_dump()))
    assert response.status_code == 200
    payload = response.json()
    assert (payload["outcome"], payload["reason_code"], payload["sources"]) == (
        "unavailable",
        "search_failed",
        [],
    )
    assert "library_search_service_failed" in " ".join(payload["notes"])
    assert errors(CONTRACTS / "dt.retrieval_search.v5.json", "response", payload) == []
    harness.web.assert_not_awaited()
