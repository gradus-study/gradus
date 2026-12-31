"""Behavioral tests for the library search deployment smoke script."""

from __future__ import annotations

import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import runpy
import sys
import threading
from typing import Any

import httpx
import pytest

from deeptutor.services.rag.library_search_client import LibrarySearchClient
from scripts import library_search_smoke as smoke
from tests._support.library_search_service import SearchService


def _client(service: SearchService) -> LibrarySearchClient:
    return LibrarySearchClient(service.url, service.token)


def _passage(
    chunk_id: str,
    text: str,
    *,
    search_view: str | None = None,
    file_name: str = "synthetic-source.pdf",
    ordinal: int = 0,
) -> dict[str, Any]:
    return {
        "chunk_id": chunk_id,
        "text": text,
        "search_view": text if search_view is None else search_view,
        "page_index": ordinal,
        "source_digest": f"digest-{chunk_id}",
        "file_name": file_name,
        "page": ordinal + 1,
        "page_label": str(ordinal + 1),
        "locator_kind": "page",
        "block_ids": [],
        "page_source": "synthetic",
        "alignment_score": None,
        "alignment_method": None,
        "reference_text": "",
        "section": None,
        "ordinal": ordinal,
        "metadata": {},
    }


def _add_document(
    service: SearchService,
    library_id: str,
    document_key: str,
    passages: list[dict[str, Any]],
    *,
    vector_enabled: bool = False,
) -> None:
    async def add() -> None:
        await _client(service).add_document(
            {
                "schema_version": "lib.add_document.v1",
                "library_id": library_id,
                "document_key": document_key,
                "vector_enabled": vector_enabled,
                "passages": passages,
                "figures": [],
            }
        )

    asyncio.run(add())


def _remove_documents(service: SearchService, library_id: str) -> None:
    async def remove() -> None:
        await _client(service).remove_document(
            {
                "schema_version": "lib.remove_document.v1",
                "library_id": library_id,
                "document_key": None,
            }
        )

    asyncio.run(remove())


def _wait_for_vectors(service: SearchService, library_id: str) -> None:
    client = _client(service)

    async def wait() -> None:
        for _ in range(2000):
            status = await client.status(
                {"schema_version": "lib.status.v2", "library_ids": [library_id]}
            )
            if status["libraries"][0]["vector_state"] == "ready":
                return
            await asyncio.sleep(0)
        raise AssertionError(f"{library_id} did not finish vector backfill")

    asyncio.run(wait())


class ServiceProxy:
    """Forward to the real service and change only the status replies for a test."""

    def __init__(self, target: str, token: str, mode: str) -> None:
        self.target = target.rstrip("/")
        self.token = token
        self.mode = mode
        self.status_calls = 0
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                forwarded = httpx.post(
                    owner.target + self.path,
                    content=body,
                    headers={
                        "Authorization": self.headers.get("Authorization", f"Bearer {owner.token}"),
                        "Content-Type": "application/json",
                    },
                    timeout=10,
                    trust_env=False,
                )
                payload = forwarded.content
                if self.path.endswith("/status") and forwarded.status_code == 200:
                    owner.status_calls += 1
                    data = forwarded.json()
                    if owner.mode == "old_version":
                        data["contract_versions"]["search"] = "lib.search.v1"
                    elif owner.mode == "loading_once" and owner.status_calls == 1:
                        data["service_state"] = "loading"
                    elif owner.mode == "loading_forever":
                        data["service_state"] = "loading"
                    payload = json.dumps(data).encode()
                self.send_response(forwarded.status_code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *_args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


@pytest.fixture
def fake_clock(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state: dict[str, Any] = {"now": 1000.0, "pauses": []}
    monkeypatch.setattr(smoke, "_now", lambda: state["now"])
    real_pause = smoke._pause

    async def pause(seconds: float) -> None:
        state["pauses"].append(seconds)
        state["now"] += seconds
        await real_pause(0)

    monkeypatch.setattr(smoke, "_pause", pause)
    return state


def _rows(captured: pytest.CaptureFixture[str]) -> tuple[dict[str, str], str]:
    lines = captured.out.splitlines()
    rows = {line.split()[0]: line for line in lines[:-1]}
    return rows, lines[-1]


def test_selected_libraries_pass_and_output_hides_content(
    library_search: SearchService, capsys
) -> None:
    alpha = library_search.fresh_label()
    beta = library_search.fresh_label()
    unrelated = library_search.fresh_label()
    _add_document(library_search, unrelated, "doc-unrelated", [])
    _add_document(
        library_search,
        alpha,
        "doc-alpha",
        [
            _passage(
                "chunk-alpha",
                "zirconium sampling theorem synthetic passage",
                file_name="secret-alpha.pdf",
            )
        ],
    )
    _add_document(
        library_search,
        beta,
        "doc-beta",
        [
            _passage(
                "chunk-beta",
                "vanadium convolution notes synthetic passage",
                file_name="secret-beta.pdf",
            )
        ],
    )

    code = smoke.main(["--libraries", alpha, beta])
    captured = capsys.readouterr()

    assert code == 0
    rows, summary = _rows(captured)
    assert rows == {
        alpha: f"{alpha} hits=1 vector=no score=yes result=pass",
        beta: f"{beta} hits=1 vector=no score=yes result=pass",
    }
    assert summary == "summary libraries=2 passed=2 failed=0"
    for secret in (
        "zirconium",
        "vanadium",
        "sampling",
        "secret-alpha.pdf",
        "chunk-alpha",
        "doc-alpha",
    ):
        assert secret not in captured.out
        assert secret not in captured.err


def test_unsearchable_libraries_fail_and_are_named(library_search: SearchService, capsys) -> None:
    empty = library_search.fresh_label()
    blank = library_search.fresh_label()
    nopassages = library_search.fresh_label()
    ok = library_search.fresh_label()
    _add_document(library_search, empty, "doc-empty", [_passage("chunk-empty", "temporary text")])
    _remove_documents(library_search, empty)
    _add_document(
        library_search,
        blank,
        "doc-blank",
        [_passage("chunk-blank", "   ")],
    )
    _add_document(library_search, nopassages, "doc-nopassages", [])
    _add_document(
        library_search,
        ok,
        "doc-ok",
        [_passage("chunk-ok", "tungsten synthetic searchable passage")],
    )

    code = smoke.main(["--libraries", empty, blank, nopassages, ok])
    captured = capsys.readouterr()

    assert code == 1
    rows, summary = _rows(captured)
    assert rows == {
        empty: f"{empty} hits=0 vector=no score=no result=fail",
        blank: f"{blank} hits=0 vector=no score=no result=fail",
        nopassages: f"{nopassages} hits=0 vector=no score=no result=fail",
        ok: f"{ok} hits=1 vector=no score=yes result=pass",
    }
    assert summary == "summary libraries=4 passed=1 failed=3"


def test_requested_missing_library_fails_and_is_named(
    library_search: SearchService, capsys
) -> None:
    missing = library_search.fresh_label()
    code = smoke.main(["--libraries", missing])
    captured = capsys.readouterr()

    assert code == 1
    rows, summary = _rows(captured)
    assert rows == {missing: f"{missing} hits=0 vector=no score=no result=fail"}
    assert summary == "summary libraries=1 passed=0 failed=1"


def test_sampled_document_must_appear_in_results(library_search: SearchService, capsys) -> None:
    label = library_search.fresh_label()
    _add_document(
        library_search,
        label,
        "a-source",
        [
            _passage(
                "chunk-source",
                "zirconium sampling theorem",
                search_view="tungsten nickel unrelated",
            )
        ],
    )
    _add_document(
        library_search,
        label,
        "b-decoy",
        [
            _passage(
                "chunk-decoy",
                "tungsten nickel unrelated",
                search_view="zirconium sampling theorem",
            )
        ],
    )

    code = smoke.main(["--libraries", label])
    captured = capsys.readouterr()

    assert code == 1
    rows, summary = _rows(captured)
    assert rows == {label: f"{label} hits=1 vector=no score=yes result=fail"}
    assert summary == "summary libraries=1 passed=0 failed=1"


@pytest.mark.parametrize(
    ("following_texts", "expected_query"),
    [
        (
            [
                "zirconium sampling theorem explains synthetic calibration with stable measurements",
                "hafnium synthetic calibration uses a longer passage with many additional words here",
            ],
            "zirconium sampling theorem explains synthetic calibration with stable",
        ),
        (
            ["zirconium sampling", "hafnium synthetic calibration notes", "tungsten"],
            "hafnium synthetic calibration notes",
        ),
        (
            ["zirconium sampling"] * 18
            + [
                "hafnium synthetic calibration notes",
                "tungsten sampling theorem explains synthetic calibration with stable measurements",
            ],
            "hafnium synthetic calibration notes",
        ),
    ],
    ids=["first-long-passage", "longest-short-passage", "only-first-twenty-passages"],
)
def test_short_opening_uses_later_passage_and_library_passes(
    library_search: SearchService, capsys, following_texts: list[str], expected_query: str
) -> None:
    label = library_search.fresh_label()
    passages = [
        _passage("chunk-title", "manual title", search_view="unrelated heading"),
        *[
            _passage(f"chunk-body-{index}", text, ordinal=index)
            for index, text in enumerate(following_texts, 1)
        ],
    ]
    for passage in passages:
        passage["source_digest"] = "digest-source"
    _add_document(
        library_search,
        label,
        "a-source",
        passages,
    )
    _add_document(
        library_search,
        label,
        "b-decoy",
        [_passage("chunk-decoy", "manual title")],
    )

    code = smoke.main(["--libraries", label])
    captured = capsys.readouterr()

    assert code == 0
    queries = [
        request["body"]["query"]
        for request in library_search.models.requests
        if request["kind"] == "rerank"
    ]
    assert queries == [expected_query]
    rows, summary = _rows(captured)
    assert rows[label].endswith("result=pass")
    assert summary == "summary libraries=1 passed=1 failed=0"


def test_require_vectors_fails_without_vector_recall(library_search: SearchService, capsys) -> None:
    label = library_search.fresh_label()
    library_search.models.failure = "embeddings"
    _add_document(
        library_search,
        label,
        "doc-novec",
        [_passage("chunk-novec", "zirconium sampling theorem")],
        vector_enabled=True,
    )

    code = smoke.main(["--libraries", label, "--require-vectors", label])
    captured = capsys.readouterr()

    assert code == 1
    rows, summary = _rows(captured)
    assert rows == {label: f"{label} hits=1 vector=no score=yes result=fail"}
    assert summary == "summary libraries=1 passed=0 failed=1"


def test_require_vectors_passes_with_vector_recall(library_search: SearchService, capsys) -> None:
    label = library_search.fresh_label()
    _add_document(
        library_search,
        label,
        "doc-vec",
        [_passage("chunk-vec", "zirconium sampling theorem")],
        vector_enabled=True,
    )
    _wait_for_vectors(library_search, label)

    code = smoke.main(["--libraries", label, "--require-vectors", label])
    captured = capsys.readouterr()

    assert code == 0
    rows, summary = _rows(captured)
    assert rows == {label: f"{label} hits=1 vector=yes score=yes result=pass"}
    assert summary == "summary libraries=1 passed=1 failed=0"

    library_search.models.failure = "rerank"
    code = smoke.main(["--libraries", label, "--require-vectors", label])
    captured = capsys.readouterr()

    assert code == 1
    rows, summary = _rows(captured)
    assert rows == {label: f"{label} hits=1 vector=no score=no result=fail"}
    assert summary == "summary libraries=1 passed=0 failed=1"


def test_contract_version_mismatch_fails(
    library_search: SearchService, monkeypatch, capsys
) -> None:
    proxy = ServiceProxy(library_search.url, library_search.token, "old_version")
    try:
        monkeypatch.setenv("LIBRARY_SEARCH_SERVICE_URL", proxy.url)
        code = smoke.main([])
    finally:
        proxy.close()
    captured = capsys.readouterr()

    assert code == 1
    assert captured.out == ""
    assert "contract_version_mismatch" in captured.err


def test_waits_for_loading_then_checks_libraries(
    library_search: SearchService, monkeypatch, capsys, fake_clock
) -> None:
    label = library_search.fresh_label()
    _add_document(
        library_search,
        label,
        "doc-slow",
        [_passage("chunk-slow", "hafnium synthetic loading passage")],
    )
    proxy = ServiceProxy(library_search.url, library_search.token, "loading_once")
    try:
        monkeypatch.setenv("LIBRARY_SEARCH_SERVICE_URL", proxy.url)
        code = smoke.main(["--wait-timeout", "10", "--libraries", label])
    finally:
        proxy.close()
    captured = capsys.readouterr()

    assert code == 0
    assert proxy.status_calls >= 2
    assert fake_clock["pauses"] == [1.0]
    rows, summary = _rows(captured)
    assert rows == {label: f"{label} hits=1 vector=no score=yes result=pass"}
    assert summary == "summary libraries=1 passed=1 failed=0"


def test_loading_timeout_fails(
    library_search: SearchService, monkeypatch, capsys, fake_clock
) -> None:
    proxy = ServiceProxy(library_search.url, library_search.token, "loading_forever")
    try:
        monkeypatch.setenv("LIBRARY_SEARCH_SERVICE_URL", proxy.url)
        code = smoke.main(["--wait-timeout", "2"])
    finally:
        proxy.close()
    captured = capsys.readouterr()

    assert code == 1
    assert captured.out == ""
    assert "service_loading_timeout" in captured.err
    assert fake_clock["pauses"] == [1.0, 1.0]


def test_require_vectors_must_name_a_checked_library(library_search: SearchService, capsys) -> None:
    only = library_search.fresh_label()
    other = library_search.fresh_label()
    _add_document(
        library_search,
        only,
        "doc-only",
        [_passage("chunk-only", "cobalt synthetic checked passage")],
    )

    code = smoke.main(["--libraries", only, "--require-vectors", other])
    captured = capsys.readouterr()

    assert code == 1
    assert captured.out == ""
    assert f"required_vectors_not_selected:{other}" in captured.err


def test_missing_service_configuration_fails(monkeypatch, capsys) -> None:
    monkeypatch.delenv("LIBRARY_SEARCH_SERVICE_URL", raising=False)
    monkeypatch.delenv("LIBRARY_SEARCH_TOKEN", raising=False)

    code = smoke.main([])
    captured = capsys.readouterr()

    assert code == 1
    assert captured.out == ""
    assert "service_configuration_missing" in captured.err


def test_cli_entrypoint_exits_with_failure_code(monkeypatch, capsys) -> None:
    monkeypatch.delenv("LIBRARY_SEARCH_SERVICE_URL", raising=False)
    monkeypatch.delenv("LIBRARY_SEARCH_TOKEN", raising=False)
    monkeypatch.setattr(sys, "argv", ["library_search_smoke.py"])

    with pytest.raises(SystemExit) as raised:
        runpy.run_path(smoke.__file__, run_name="__main__")
    captured = capsys.readouterr()

    assert raised.value.code == 1
    assert captured.out == ""
    assert "service_configuration_missing" in captured.err
